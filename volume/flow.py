"""The volume rules, pure: what the listener hears is the Windows volume plus the player's gain, both in dB.

`Flow` takes inputs (a Windows reading, a device change, a page report, a key, a tick every 250 ms) and returns a list
of actions: set Windows, publish the state, record a like, log a decision. It does no I/O, reads no clock, starts no
thread and draws no random number: `now` is the caller's monotonic time in integer milliseconds. The owner performs the
actions in list order, and after a SetWindows or SetWindowsPct it calls `set_result` for it before any other input;
the actions after the Set in the same list come after that `set_result`. A set whose outcome is 'unknown' (it went
through, but its read-back failed) waits for its read-back: the owner reads Windows again at once, after a reacquire if
needed, before any other input, and passes that reading to `reading` (db None if the read fails too), or to `device`
if `device_id()` changed (None if there is no device). `device` and `follow` also end the wait; until it ends the flow
asks for no other Windows set. The read-back of a SetWindows re-baselines the flow and is never the listener's: it
opens or extends no gesture, makes no like and sets no level. What a raise gave beyond its target comes off the gain,
and what it did not give is not given back; the gain makes up a down step's lowering up to what it asked plus one
rounding of the endpoint, never above what was heard before it. So a read-back can leave the music quieter than
planned, never louder. The accepted cost: a change the listener makes between the set and its read-back is not seen
as theirs (a raise there is taken off the gain; a lowering there is kept, except up to one rounding of the endpoint
after a down step, and sets no level), so the owner keeps that window short. The accepted exception: a hold step's
read-back is the held key's lowering, as a 'moved' hold step is (R6); making it up with the gain would undo the
listener's own lowering. docs/adr/0009 says why this module alone owns the Windows volume.
Units: dB as float, Windows percent as float 0..100.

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
    change of lead (follow, or adopt while leading) or of device settles an open gesture at once, by its record (for
    the device it was made on), and the next lead entry keeps a level follow() settled while the store's view of that
    device (its levels after its '' level moved and its ceilingDb filled) still holds the level from before it, so an
    in-place page swap never loses it. A failed read is no change: an open gesture stays while Windows is unknown, and
    it does not settle then, however long that lasts (follow, adopt and device still end it), because the listener may
    be moving Windows unseen. When the flow made no Windows set since (none while Windows is unknown; a hold step is
    the listener's own), the first known reading is the gesture's next change, judged against the last Windows known,
    and the gesture settles SETTLE_MS after it. When the flow's own SetWindows went through unseen (a second failed
    read keeps that), that reading moves the gesture's start by all that moved meanwhile, up or down, so none of it
    counts. A first hold step whose re-read fails opens no gesture (none is open yet): its lowering sets no level.
    During an in-place page swap, from the new page's lead entry to its first report, nobody knows whether the music
    sounds: a change made then while not muted waits for that report, and the gesture neither settles nor loses that
    change to a silence clamp meanwhile. A first report that says the music sounds makes the change sounded; one that
    says it does not, or no report before the swap ends, leaves it made in silence. A change of lead or of device before
    that report settles the gesture with the change counted as made in silence (the eighth review of #282). The flow
    cannot tell a change made in that window while the music was in fact silent (the new page paused, or not playing
    yet) from a heard one, so a first report that says the music sounds makes it sounded too, and a raise there can
    set a higher level and make a like: an accepted cost (the ninth review of #282). The owner closes the window: it
    passes the new page's sounding state from its hello with page() right at adopt(), so the flow knows at once
    whether the music sounds and no change has to wait.
R4  Return: while audible and nothing else is going on, Windows moves toward WINDOWS_HOME (the owner 2026-12-08), one
    step at most every MOVE_EVERY_MS, each step made up by the gain. Down: Windows first, then the gain up by all
    Windows gave, rounding included, as far as the gain's room to 0 dB allows; a move beyond that room only makes the
    music quieter. Up: only from a page that plays the published gain; the gain down first, Windows up only once the
    page plays the lower gain and while the music is audible, then the gain back by what Windows did not give (never
    more than the step took), or down by all it gave beyond what was asked. The gain never goes above 0 dB. The
    read-back of the flow's own set is never the listener's: it opens no gesture and never sets the level. Once a step
    moved more than it asked, every step measures the endpoint's step where it landed (one percent point: |delta dB| /
    |delta percent|). While Windows stays there, a down step is whole such steps and none is taken while the gain has
    less room than one, and no step is taken while one is over MAX_INC_FOR_RETURN_DB, as for an endpoint that reports
    such an increment.
R5  Key tap (the owner 2026-12-08 and 2026-12-31, #354): the level is the most the listener wants to hear. Under it a
    tap raises what is heard by a third of the loudness left up to it, and never past it; when that third is under
    TAP_MIN_DB, too little to hear, it goes all the way to the level. Within TAP_MIN_DB of the level counts as at it
    (the rest of the way would not be heard either). When the endpoint's increments cut the plan below TAP_MIN_DB it
    takes the fewest whole increments that make TAP_MIN_DB, if they still end at or under the level; else it counts
    as at the level. At the level a tap raises the level itself, the same way, toward the system's top: Windows at 100% with
    the gain at 0 dB (the endpoint's range top, top_db at device(); TOP_DB when it did not say), nothing within
    AT_LEVEL_DB of it. The gain first, Windows for the rest: under the level the Windows part snaps down to whole
    increments (up to the fewest that make TAP_MIN_DB, as above), over it it rounds up, never past 100%. What a tap at the level made heard is the new level, by what
    really rose: the gain's part at once, the Windows part once its set's result or read-back shows it landed, or, for a
    set nobody saw land, once the next known reading shows it (nothing for a set that failed or was overtaken). Inside
    an open gesture that level is the gesture's (R3); a later change of the listener's in that gesture is judged from
    it: one that leaves heard LOWER_DB or more under it is a lowering and sets what was heard after it.
    One like, of what it raised: the gain's part, and the Windows part as far as its set's result or read-back shows it
    landed, so a tap with a Windows part likes when that result comes, and its answer (the flow's `tap_said`) becomes
    no_room when nothing it could see rose (a set nobody saw land may still have raised Windows by about the part
    asked, or by up to one rounding of the endpoint more; under the level whatever that puts over the level comes off
    at the next known reading's clamp, R7, and none of it is liked). Nothing while silent; nothing, said so (no_room),
    with nothing to raise (the gain at 0 dB and Windows at 100% or out of reach: audio elsewhere, a set waiting for its
    read-back), and nothing while Windows is unknown and the music may sound (windows_unknown: the flow cannot tell
    how far below the level it is; Windows stays unknown after a failed read or a set nobody saw land until a reading
    comes, so it is the next tap that says so; a tap whose own set went unseen says no_room only when its gain took
    nothing). While a gesture is open the level is the one it will set (R3), while a raise waits for its read-back
    Windows is where that raise put it, and while an up step waits for a page that has not played its lowered gain
    the tap plans from the gain before that step.
R6  Hold (the key held longer than 500 ms, the owner 2026-12-30; keys.py decides when): Windows down HOLD_STEP_PCT
    points at most every HOLD_EVERY_MS while the keys keep repeating; it is the listener's lowering and settles like
    one (R3).
R7  Silence clamp: while the music does not sound (at every tick, and at the reading of a Windows raise made in
    silence), at the moment it starts sounding, at lead entry, on a device change and at the first known reading after
    Windows was unknown, gain = max(floor, min(gain, level - Windows)). While a
    gesture is open, the level here is the one that gesture will set when it settles (R3), so a raise made while the
    music sounded survives a pause before it settles, and a failed read in the middle of a hand raise takes nothing
    back. While Windows is unknown, the clamps use Windows as the flow planned it: the last Windows known, or the target
    of the flow's own set that went through unseen (its re-read failed, or follow() ended its wait; the tenth review of
    #282: by the last Windows known, a louder new page after an up step's unseen set stayed over the level by the step);
    the silence clamp at the failed read itself and at every tick only while the flow knows the music is silent (not
    sounding, or muted), and the clamps at the moment it starts sounding and at lead entry. A failed read knows nothing
    about mute: it keeps the last mute state known (#284's adapter sends a failed read as unmuted). The first known
    reading after a failed read (or after follow() ended a set's wait) takes off only what rose while Windows was
    unknown: heard as the flow planned it stays (the last Windows known, or the target of the flow's own set that went
    through unseen, with the gain now), and older excess over the level (a raise too small to set it, a gain held at its
    floor) waits for the silence clamp, which is never heard (the sixth and seventh reviews of #282). A Windows raise
    made in silence, or while the flow could not read Windows and no gesture took it (R3), never comes back as louder
    music, while Windows itself just moves (the owner 2026-12-29). Lead entry clamps whether or not the page already
    sounds, and whichever of page() and adopt() comes first. After an in-place page swap (follow(), then lead entry) the
    music may still sound, so until the new page's first report after that lead entry the clamp there, the one when that
    report says it sounds and the silence clamps meanwhile keep heard as it was just before follow(), as the flow
    planned it (a set waiting for its read-back by its target, an up step still waiting for the page with its gain given
    back), and as it was right after the last change of a gesture made during the swap (R3), while the music may sound:
    no report since said it stopped, a page reported within SOUNDING_STALE_MS, and Windows is neither muted nor under
    SILENT_PCT (the seventh, eighth and tenth reviews of #282). follow() ends a set's wait for its read-back as a failed
    re-read does, so that read-back keeps heard as the flow planned it while the music may sound, whichever reports came
    since the lead entry. The swap's heard ends SOUNDING_STALE_MS after follow() if no lead entry came, whatever reports
    come meanwhile. So the swap is never an audible drop: older excess over the level comes off at the next silence, and
    only what is over both (a page that plays louder, Windows raised while nobody led) comes off at once. A re-adopt
    (adopt while leading, as when the new page's report came before follow() or follow() was lost) while the music may
    sound (the page sounds or the swap's heard holds; not muted; Windows not known under SILENT_PCT) keeps heard just
    before it, by Windows as the flow planned it and its own gain: the gain becomes the lower of the flow's and the
    page's, and the clamp takes nothing more off; during a swap that heard stays kept until the swap ends. A newer,
    lower level from the store waits for that silence too (an accepted cost: never louder than before). A re-adopt while
    the music is known silent (paused, muted, Windows under SILENT_PCT, no report for SOUNDING_STALE_MS) clamps to the
    level, and so does a lead entry after follow() once the swap has ended, or with no swap, even while the music
    sounds. The first lead entry after a worker restart, which the owner says (adopt's `restarted`), keeps heard as the
    page last played it as a swap's heard, while Windows still reads what the earlier flow last published (the second
    review of #285); a clamp the earlier flow made within one delivery of the restart is undone until the next
    silence (an accepted cost, the eleventh review of #282).
R8  First look: no level known for this device and the music sounds with no gesture open: the level is what is heard
    (dev/SPEC.md V8).
R9  One level per output device; '' holds a level set before the device was known. The gain is one value.
R10 The keys' own label and the end of the flyout presses belong to keys.py (agent design choice 2026-12-30); here a
    tap only answers what it did (`key_up` returns `said`; the owner answers with `tap_said` once the actions are
    done, so a Windows part that did not land is never called 'raised').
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
AT_LEVEL_DB = 0.05           # a tap within this of the system's top is at it, and raises nothing (R5)
TAP_MIN_DB = 1.0             # a third smaller than this is not heard: the tap goes all the way instead (R5, #354)
TOP_DB = 0.0                 # Windows' 100% in dB when the endpoint did not say (most endpoints' range ends there)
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
        self.top_db = None                # R5: the endpoint's 100% in dB (the top of its range), None = unknown
        self.eff_inc_db = 0.0             # R4: the endpoint's step where the last step landed, 0.0 = not learned
        self.eff_at_db = None             # R4: where that was; the step counts only while Windows is still there
        self.routed = True                # the page's audio goes to this endpoint
        # R3: {'start_db', 'last_at', 'sounded', 'heard', 'maybe', 'moment', 'source', 'tap_level', 'tap_after'}
        self.gesture = None
        self.pending = None               # R4: {'kind', 'phase', 'target_gain', 'want', 'deadline', 'ready_at'}
        self.hold = None                  # R6: {'id', 'last_repeat'}
        self.readback = None              # a SetWindows or SetWindowsPct whose outcome was 'unknown'
        self.tap_said = None              # R5: what the last key_up said, as its actions turned out (see key_up)
        # R5: a tap whose Windows part waits for its result, with what it planned; its like comes with that result.
        self._tap = None
        self.raise_times = []
        self.last_drain_at = now
        self.last_move_at = None          # None: no return step yet
        self.stuck = 0
        self.rest_until = now
        self._page_sounding = False
        self._reported = False            # a page() came since the flow began or since follow()
        self._page_at = now
        self._moment = None
        self._moment_at = now
        self._last_hold_step = None
        self._follow_level = None         # R3: the level follow() just settled, for the next lead entry
        # R3, R7: {'db', 'own', 'target'} from the moment a failed read made Windows unknown until the next finite
        # reading: the last Windows dB known, whether the flow's own SetWindows went through unseen, and that set's
        # target dB (None for a plain failed read). With 'follow': True when follow() ended a set's wait instead (the
        # first known reading then keeps heard as planned only while the music may sound). Set only while Windows is
        # unknown; device() drops it (another endpoint, or a new baseline of this one).
        self._gap = None
        # R7: heard just before follow(), as the flow planned it, while the music may have sounded then (or, at the
        # first lead entry after a restart, heard as the page last played it); the clamps keep it until the new page's
        # first report after the next lead entry (an in-place page swap). None otherwise.
        self._swap = None
        self._swap_at = now               # R7: when it was kept; with no lead entry after follow() it ends 15 s later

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

    def _may_sound(self) -> bool:
        """Whether the music may be heard: the page says it sounds, or a page swap began while it may have (and no
        report since said it stopped); and Windows is neither muted nor known under SILENT_PCT."""
        if not (self.sounding or self._swap is not None) or self.muted:
            return False
        return self.windows_db is None or (self.windows_pct is not None and self.windows_pct >= SILENT_PCT)

    def _planned_windows(self) -> float | None:
        """R7: Windows as the flow planned it. The target of the flow's own SetWindows that went through unseen: one
        that waits for its read-back, or, while Windows is unknown, one whose re-read failed or whose wait follow()
        ended (the gap's). Else the last Windows known (the gap's while a failed read left Windows unknown). None with
        none. From the last Windows known, an up step's own raise was taken for older excess (the tenth review of #282:
        a louder new page stayed 0.5 dB over the level)."""
        if isinstance(self.readback, SetWindows):
            return self.readback.target_db
        if self.windows_db is not None:
            return self.windows_db
        gap = self._gap
        if gap is None:
            return None
        return gap['db'] if gap['target'] is None else gap['target']

    def _heard_last_known(self) -> float | None:
        """Heard as the flow planned it: by _planned_windows, with the gain now; or None."""
        windows = self._planned_windows()
        return None if windows is None or self.gain_db is None else windows + self.gain_db

    def _swap_kept(self) -> float | None:
        """R7 during an in-place page swap, while the music may still sound: heard just before follow(), or heard right
        after the last change of a gesture made during the swap when that is higher (R3: its change waits for the first
        report); else None."""
        if self._swap is None or not self._may_sound():
            return None
        maybe = self.gesture['maybe'] if self.gesture is not None else None
        return self._swap if maybe is None else max(self._swap, maybe['heard_db'])

    def _end_swap(self, sounded: bool) -> None:
        """R3, R7: an in-place page swap ends. A change a gesture made during it while not muted was waiting for the
        new page's first report: it counts as sounded only when the report that ends the swap says the music sounds,
        else as made in silence (no report before the swap ends included; the eighth review of #282)."""
        gesture = self.gesture
        if gesture is not None and gesture['maybe'] is not None:
            if sounded:
                gesture['heard'], gesture['sounded'] = gesture['maybe'], True
            if gesture['tap_after'] == 'maybe':
                gesture['tap_after'] = 'heard' if sounded else None
            gesture['maybe'] = None
        self._swap = None

    def state(self) -> dict:
        return {'lead': self.lead, 'gainDb': self.gain_db, 'levelDb': self.level_db, 'levels': dict(self.levels),
                'raiseTimes': list(self.raise_times), 'lastDrainAt': self.last_drain_at,
                'windowsDb': self.windows_db, 'windowsPct': self.windows_pct, 'muted': self.muted,
                'deviceId': self.device_id, 'sounding': self.sounding, 'audible': self.audible,
                'routed': self.routed, 'gesture': self.gesture is not None,
                'pending': self.pending['kind'] if self.pending else None}

    # ---- inputs ----

    def adopt(self, report: dict, now: int, *, restarted: bool = False) -> list:
        """Lead entry from the active page's report {'appliedGainDb', 'store'}; again while leading: re-adopt.

        A level the flow's own follow() just settled stays when the store's view of that device (its levels after its
        '' level moved and its ceilingDb filled) still holds the level from before the settle, or nothing when there
        was none (R3). It ends with the silence clamp (R7) whether or not the page sounds, so the result is the same
        whichever of page() and adopt() the owner calls first. After follow(), while the swap's heard holds and the
        music may sound, the clamp keeps heard as it was just before follow() (an in-place page swap is never an
        audible drop): it lowers the page only by what is over both that and the level, a page that plays louder or
        Windows raised while nobody led. A re-adopt while the music may sound (the page sounds or the swap's heard
        holds; not muted; Windows not known under SILENT_PCT) keeps heard just before it, with its own gain and Windows
        measured as the clamp measures it: as read while Windows is known (a set waiting for its read-back has not moved
        it yet), as the flow planned it (R7) only while Windows is unknown. The gain becomes the lower of the flow's and
        the page's, and the clamp takes nothing more off, so older excess and a level the store filled for a device the
        flow had none for wait for the next silence. Otherwise (the music known silent, or a lead entry once the swap
        has ended or with none) it clamps to the level, even while the music sounds. While Windows is unknown, it clamps
        with Windows as the flow planned it (R7). A re-adopt while a down step waits for the page to play its raised
        gain, or while an up step waits for the page, takes the page's older or lowered gain, so that step's own
        lowering of heard is never made up: quieter by that step, never louder (an accepted cost, the ninth and tenth
        reviews of #282).

        The owner passes the sounding state of the report that brings the new page (its hello) with page() right at
        adopt(): just before it, or right after it with no other input between; either order gives the same result.
        Then the flow knows at once whether the music sounds, and no change made after the lead entry waits for a
        report (R3).

        restarted: the owner says this lead entry is the first of a new Flow while the page may have played under an
        earlier one (the worker restarted). The store's windowsDb and deviceId are then what the earlier flow last
        published. When they are this device's and Windows still reads that value within EPS_DB, heard as the page
        last played it (that windowsDb plus the page's applied gain) stays as the swap's heard does (R7): until the
        new page's first report after this lead entry, and while the music may sound, unless a report before it said
        the music does not sound. So a restart is never an audible drop, and older excess comes off at the next
        silence (the second review of #285). The same holds for a clamp the earlier flow made within one delivery of
        the restart: published, but not yet played and reported by the page when the worker stopped, it is undone
        until the next silence, because the page reports the gain from before it (an accepted cost, the eleventh review
        of #282): by however much that clamp took off (the walks found up to about 34 dB, a lead-entry cut the page
        had not played yet), never louder than what the page was playing. A Windows raise the earlier flow read in
        silence is not among them: it is clamped at its reading (see reading()). A gesture still open at the restart is
        lost with the earlier flow: its raise stays heard until the next silence, then the stored level applies, with no
        like (an accepted cost, the twelfth review of #282; a planned restart settles it first, #285). Default False:
        lead entry as before."""
        before, out = self.state(), []
        reentry = self.lead
        # R7: a re-adopt while the music may sound keeps what is heard just before it (the eighth review of #282),
        # measured as the clamp below measures Windows: by windows_db while it is known (a set waiting for its
        # read-back has not moved it yet), as the flow planned it only while Windows is unknown. By a down step's
        # waiting target, heard came out one step low and the clamp took older excess off while the music played (the
        # eleventh review of #282).
        heard_before = None
        if self.lead and self._may_sound():
            heard_before = self.heard_db if self.windows_db is not None else self._heard_last_known()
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
        kept, self._follow_level = self._follow_level, None
        self._move_unknown_device_level()
        if _finite(store.get('ceilingDb')):
            # An old page's store {gainDb, ceilingDb} gives the current device's level.
            self.levels.setdefault(self._key, float(store['ceilingDb']))
        if kept is not None:
            # R3: follow() settled a gesture and published the new level, but the store still holds that device's
            # level from before the settle (or nothing at all for it): the page had not stored that Publish when it
            # swapped. The flow's level is the newer one, whichever device is current now; taking the store's would
            # drop a raise while the music plays (the review of #282). The store's view is the levels above, from the
            # store alone (follow() set kept, so this is a lead entry, not a re-adopt), after its '' level moved and
            # its ceilingDb filled the current device. Any other value there is newer still (another page's own flow
            # set it while this one followed) and wins. A level settled before the device was known ('') went to the
            # current device with the store's '' level.
            key = kept['key'] or self._key
            if self.levels.get(key) == kept['was']:
                self.levels[key] = kept['level']
        self.lead = True
        self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, gain))
        self.applied_db = float(applied) if _finite(applied) else None
        played = store.get('windowsDb')
        if (restarted and not reentry and _finite(played) and _finite(applied) and self.windows_db is not None
                and isinstance(store.get('deviceId'), str) and store['deviceId'] == self.device_id
                and abs(self.windows_db - float(played)) <= EPS_DB and (self._page_sounding or not self._reported)):
            # R7 at the first lead entry after a restart: the page has played on with the gain it reports, on Windows
            # as the earlier flow last read it, so heard as it last played stays until its first report, as across a
            # page swap. A Windows change since (made while nobody led) or another device clamps as before.
            heard = float(played) + self.gain_db
            self._swap = heard if self._swap is None else max(self._swap, heard)
            self._swap_at = now
        self.gesture = self.pending = self.hold = None
        self.stuck = 0
        self.rest_until = now
        out.append(Log('adopt', {'gain_db': self.gain_db, 'level_db': self.level_db}))
        # R7 at lead entry; while Windows is unknown, with Windows as the flow planned it: the page's gain may
        # be louder than the level there, and nothing else would clamp before Windows is read again. After follow(),
        # while the music may sound, heard just before it stays (the seventh review of #282); at a re-adopt, heard just
        # before the re-adopt: a page swap whose follow() was lost, or whose new page reported first, is never an
        # audible drop either (the eighth review of #282).
        kept = self._swap_kept()
        if heard_before is not None:
            kept = heard_before if kept is None else max(kept, heard_before)
            if self._swap is not None:
                # A re-adopt during a swap: what it keeps stays kept until the swap ends, so the next silence clamp
                # does not take off a change it settled as made in silence while the music may still sound.
                self._swap = max(self._swap, heard_before)
        self._clamp('lead entry', out, last_known=True, kept=kept)
        return self._finish(before, out, always=True)

    def follow(self, now: int) -> list:
        """Lead off: an old page runs its own flow. Levels, raises and Windows are kept; an open gesture settles now.
        An up step still waiting for the page gives its gain back first (R4). While the music may sound, heard just
        before this, as the flow planned it (by the target of a SetWindows waiting for its read-back), is kept for the
        clamps of the next lead entry (R7: an in-place page swap), for SOUNDING_STALE_MS if no lead entry comes. A set
        waiting for its read-back stops waiting as at a failed re-read: Windows is unknown until the next reading, the
        owner's read-back, which is then a new baseline, and until then the clamps count the set's move as made (R7).
        The next lead entry clamps with that reading, or, if the lead entry came first, it clamps with the set's
        target and that reading clamps (Windows known again), keeping heard as the flow planned it while the music
        may sound, whichever reports came since. A down step's own lowering is not made up then: quieter by that step,
        never louder (an accepted cost). Called again while following, it changes nothing."""
        before, out = self.state(), []
        if self.lead:
            # R3: the lead ends, so the gesture does: what the listener set while the music sounded is kept. The next
            # lead entry keeps a level this settle changed (see adopt); a repeated follow() must not forget it.
            key, was = self._key, self.level_db
            self._settle(now, out, why='follow')
            self._follow_level = {'key': key, 'was': was, 'level': self.level_db} if self.level_db != was else None
            if self.pending is not None and self.pending['phase'] == 'await_page':
                # R4: an up step still waiting for the page never moved Windows, and the old page may still play the
                # gain from before it: that gain goes back first, as at the step's deadline, so the swap does not take
                # it off (the tenth review of #282: 0.5 dB came off at the lead entry while the music played).
                self._restore_up_gain()
            # R7: the page may swap itself in place while the music plays on (the seventh review of #282). Heard just
            # before the swap is kept for the clamps until the new page's first report after the next lead entry: as
            # the flow planned it, so while a SetWindows waits for its read-back, by that set's target (the tenth
            # review of #282: by its start, an up step's raise came off while the music played, and a page that played
            # up to a down step louder stayed).
            self._swap = self._heard_last_known() if self._may_sound() else None
            self._swap_at = now
        over = None
        if self.readback is not None:
            # R5: nobody saw where a tap's Windows part landed, so its like counts only the gain's part. A tap at the
            # level keeps its plan with the gap, as at a failed re-read (the second review of #356).
            tap = self._tap
            over = tap if tap is not None and tap['action'] == self.readback and tap['over'] else None
            self._tap_result(self.readback, None, out)
            # The set went through to somewhere the flow has not read: Windows is unknown until the next reading, so
            # that reading is never taken for the listener's change, even if a new lead entry comes before it. The wait
            # ends as at a failed re-read: the set's move went through unseen (a hold step's is the listener's own), so
            # until that reading the clamps use its target, and that reading keeps heard as the flow planned it while
            # the music may sound, whichever reports came between (R7, the tenth review of #282).
            if self.windows_db is not None:
                own = isinstance(self.readback, SetWindows)
                self._gap = {'db': self.windows_db, 'own': own, 'target': self.readback.target_db if own else None,
                             'follow': True, 'tap': over}
            self.windows_db = self.windows_pct = None
        self.lead = False
        self.gain_db = self.applied_db = None
        self.gesture = self.pending = self.hold = self.readback = None
        # The page that reported has given up; its last sounding report must not count at the next lead entry.
        self._page_sounding = self._reported = False
        out.append(Log('follow', {}))
        return self._finish(before, out, always=True)

    def reading(self, db: float | None, pct: float | None, muted: bool, now: int) -> list:
        """The Windows volume as read now; db None: unknown (the adapter is failing). After a set whose outcome was
        'unknown', this reading is that set's read-back. A SetWindows's read-back re-baselines the flow (see _moved):
        no gesture, no like, no level, and heard ends no higher than the flow planned. A change the listener made
        between the set and this reading is not seen as theirs; it can only leave the music quieter than planned. A
        hold step's read-back is the listener's lowering anyway (R6). A failed read (db None) ends a pending step and
        the wait, and keeps an open gesture; it knows nothing about mute, so it keeps the last mute state known (its
        own `muted` can only add a mute: #284's adapter sends False), and while the music is silent it clamps (R7)
        with Windows as the flow planned it before forgetting it. While leading, the first known reading after Windows
        was unknown clamps (R7), as a device change does: with no gesture open it is a new baseline; with one open it is
        that gesture's next change when the flow made no Windows set since, else its start moves by all that moved
        (R3). The clamp's ceiling is the level the gesture will set, or heard as the flow planned it when that is
        higher: the last Windows known, or the target of the flow's own set that went through unseen, with the gain
        now. It takes off only what rose while Windows was unknown. After follow() ended a set's wait that heard counts
        only while the music may sound, whichever reports came since the lead entry (R7). While leading and silent, a
        reading that shows Windows raised clamps at once (R7), as the next tick would, so no Publish carries the raise
        unclamped (a worker restart right after it would keep it as heard; the eleventh review of #282). Other readings
        in silence add nothing over the level and leave the clamp to the tick. A tap's set ends here (R5, see key_up):
        its read-back says how far its Windows part landed; a failed re-read counts none of it."""
        before, out = self.state(), []
        action, self.readback = self.readback, None
        if action is not None and _finite(db):
            # The set went through, and this is where Windows is now (a SetWindows is made only while leading, and
            # follow() ends the wait). The reading also says whether Windows is muted.
            self.muted = bool(muted)
            out.append(Log('readback', {'kind': action.kind, 'windows_db': float(db)}))
            self._moved(action, float(db), pct, now, out, readback=True)
            self._tap_result(action, float(db) - action.basis_db, out)
        else:
            # R5: a tap's re-read that fails too shows nothing of its Windows part. A tap at the level keeps its plan
            # with the gap, so the first known reading can raise the level by what it shows landed (see _windows_read).
            tap = self._tap
            over = tap if tap is not None and action is not None and action == tap['action'] and tap['over'] else None
            self._tap_result(action, None, out)
            # A failed re-read of a SetWindows leaves that set's move unseen; a hold step's move is the listener's.
            self._windows_read(db, pct, muted, now, 'hand', out, own=isinstance(action, SetWindows),
                               target=getattr(action, 'target_db', None))
            if over is not None and self._gap is not None:
                self._gap['tap'] = over
        return self._finish(before, out)

    def device(self, device_id: str | None, db, pct, muted: bool, inc_db: float, now: int, *,
               top_db: float | None = None) -> list:
        """A new output endpoint (None: no device): a new baseline. An open gesture settles first, by its record, for
        the device it was made on, as at follow(): a switch within the settle keeps what the listener set there.
        top_db: the endpoint's 100% in dB (the top of its range), for a tap at the level (R5); None when unknown."""
        before, out = self.state(), []
        if self.lead:
            # R3: the gesture ends with its device. Dropped, a raise made while the music sounded was lost, and the
            # device clamp took it off when the listener came back to that device (the sixth review of #282).
            self._settle(now, out, why='device')
        self._tap_result(self.readback, None, out)      # R5: a tap's Windows part on the old baseline, never seen
        self.gesture = self.pending = self.hold = self.readback = None
        self._gap = None                                # the last Windows known was the old baseline's
        self._swap = None                               # so was heard before a page swap
        self.stuck = 0
        self.eff_inc_db, self.eff_at_db = 0.0, None     # a new endpoint rounds its own way
        self.device_id = device_id
        self._move_unknown_device_level()
        self.windows_db = float(db) if _finite(db) else None
        self.windows_pct = float(pct) if _finite(pct) and self.windows_db is not None else None
        self.muted = bool(muted)
        self.inc_db = float(inc_db) if _finite(inc_db) and inc_db > 0 else 0.0
        self.top_db = float(top_db) if _finite(top_db) else None
        out.append(Log('device', {'device_id': device_id, 'windows_db': self.windows_db, 'inc_db': self.inc_db,
                                  'top_db': self.top_db}))
        # R7 even while sounding: a switch is a jump in loudness anyway, and the new device must not be louder.
        self._clamp('device', out)
        return self._finish(before, out, always=True)

    def page(self, sounding: bool, moment: dict | None, applied_db: float | None, routed: bool, now: int) -> list:
        """A report from the active page: whether music sounds, where it is, the gain it plays, where its audio goes.
        The first report after a lead entry ends a page swap's kept heard (R7), and so does any report that the music
        does not sound; it also says whether a change a gesture made during the swap sounded (R3)."""
        before, out = self.state(), []
        sounding = bool(sounding)
        if sounding and not self.sounding:
            # R7 at the moment the music starts sounding, with the state from before this report; while Windows is
            # unknown, with Windows as the flow planned it (the sixth and tenth reviews of #282). The first report
            # after an in-place page swap's lead entry keeps heard from before the swap: the music may have played on.
            self._clamp('starts sounding', out, last_known=True, kept=self._swap_kept())
        if self.lead or not sounding:
            # R3, R7: this report ends the swap, and it judges a change made during it (the eighth review of #282).
            self._end_swap(sounding)
        self._page_sounding, self._reported = sounding, True
        self._page_at = now
        self._moment = dict(moment) if isinstance(moment, dict) else None
        self._moment_at = now
        if _finite(applied_db):
            self.applied_db = float(applied_db)
        self.routed = bool(routed)
        self._see_ack(now)
        return self._finish(before, out)

    def set_result(self, action, outcome: str, after_db: float | None, after_pct: float | None, now: int, *,
                   muted: bool | None = None) -> list:
        """What the owner's SetWindows or SetWindowsPct did:

        'moved'    Windows is now after_db / after_pct.
        'changed'  someone else moved Windows first (compare-and-set); after_* is that reading, and the set did not
                   happen. `muted` is the mute state read with it: a change made while muted is not heard (R3). None
                   keeps the mute state the flow had.
        'failed'   nothing moved.
        'unknown'  the set went through but its read-back failed (after_* None). The step is neither undone nor booked
                   as the listener's: it waits for its read-back, the reading the owner takes at once (or device()).
                   That read-back re-baselines the flow (see reading). Until then the flow asks for no other Windows
                   set."""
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
            self._tap_result(action, 0.0, out)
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
            self._windows_read(after_db, after_pct, self.muted if muted is None else muted, now, 'hand', out)
            self._tap_result(action, 0.0, out)          # a tap's Windows part did not happen
            return self._finish(before, out)
        if outcome != 'moved':
            raise ValueError(f'unknown set outcome {outcome!r}')
        self._moved(action, after_db, after_pct, now, out)
        self._tap_result(action, after_db - action.basis_db if _finite(after_db) else None, out)
        return self._finish(before, out)

    def key_up(self, now: int) -> tuple[list, str]:
        """R5, a tap of the volume key. Returns (actions, said): raised, silent, no_level, no_room,
        windows_unknown or forward.

        It never says it raised more than it did, and its like carries only what it really raised: the gain's part,
        and the Windows part as far as it landed (cut to nothing for audio elsewhere, Windows at 100% or a set waiting
        for its read-back, and in whole increments of the endpoint: down under the level, up at it). A tap with no Windows part records its like
        here. A tap with one records it when its set's result says what landed (set_result: 'moved' up to the part
        asked, 'failed' and 'changed' nothing; 'unknown' at its read-back, by what that reading shows, and nothing when
        that read fails too or follow() or device() ends the wait first), so `said` is 'raised' for now. With nothing
        to raise in the plan (the gain at 0 dB, and Windows at 100% or out of reach: audio elsewhere, a set waiting for
        its read-back; a share for Windows under one increment goes on to raise the level instead) it says no_room, records no like and changes
        nothing, pending steps included (the second review of #285, p3_tap_at_track_start: the tap said 'raised' and
        recorded a like of all it planned, though only the gain's part rose, or nothing at all with the gain at 0 dB).
        While Windows is unknown (a failed read not read again yet, an earlier set nobody saw land, no endpoint) and
        the music may sound (the page says it sounds and the last mute state known is unmuted), it says windows_unknown
        and changes nothing: heard is unknown, so a raise could go over the level, and 'silent' would tell the listener
        the music does not play (the review of the keys' join into #285: «Музыка не играет» while the music played).
        A failed read keeps the last mute state known, so after a mute whose unmute was not read it still says
        'silent' until a reading comes, as it does while muted or paused.

        `tap_said` holds the last tap's said as its actions turned out: 'raised' while anything it raised stands, and
        'no_room' once its set's result shows that nothing it could see rose. A set nobody saw land (its read-back
        failed too, or follow() or device() ended the wait) may still have raised Windows by about the part asked, or
        by up to one rounding of the endpoint more; whatever that puts over the level comes off at the next known
        reading's clamp (R7), and none of it is liked (the eleventh review of #282, probe11 T1: a failed,
        pre-empted or half-landed Windows part still counted in the like and the answer). The owner performs the
        actions and then answers the tap with `tap_said`.

        While an up step waits for the page and the page has not said it plays the step's lower gain yet, the page may
        still play the gain from before the step: the tap plans from that gain, given back first, as follow() and the
        step's deadline give it back (the eleventh review of #282, probe11 T2: planned from the lowered gain, the
        step's unplayed lowering counted as raised, and a tap smaller than the step left the music quieter)."""
        tap = self._tap
        if tap is not None:
            tap['last'] = False           # this tap answers for itself; that one's result no longer changes the answer
        actions, said = self._tap_now(now)
        self.tap_said = said
        return actions, said

    def _tap_now(self, now: int) -> tuple[list, str]:
        """R5: the tap itself (see key_up)."""
        if not self.lead:
            return [], 'forward'
        if not self.audible:
            # Windows unknown while the music may sound: the flow cannot see how far below the level it is, and the
            # music plays, so neither a raise nor 'silent' is true (see key_up).
            unknown = self.windows_db is None or self.windows_pct is None
            return [], 'windows_unknown' if unknown and self.sounding and not self.muted else 'silent'
        # R5 against the level an open gesture will set (R3), the ceiling the silence clamp uses too (R7): right after
        # a hand lowering the tap is at that lower level, and a tap above it would be taken back at the next silence.
        level = self._gesture_level(self.gesture)
        if level is None:
            return [], 'no_level'
        pending = self.pending
        # R4: an up step still waiting for the page, which has not said it plays the lower gain, gives that gain back
        # before the tap plans (see key_up), as follow() does; only when the tap raises anything.
        restore = (pending is not None and pending['kind'] == 'up' and pending['phase'] == 'await_page'
                   and pending['ready_at'] is None)
        gain = self.gain_db + (pending['want'] if restore else 0.0)
        windows = self._windows_for_tap()
        heard = windows + gain
        # Under the level: a third of what is left up to it, never past it, the Windows part down to whole increments.
        # Within TAP_MIN_DB of the level counts as at it: going the rest of the way would not be heard (the owner
        # 2026-12-31, #354; the drain leaves heard just under the level within minutes of setting it).
        to_gain = to_windows = 0.0
        if heard < level - TAP_MIN_DB:
            # When the increments cut the third below TAP_MIN_DB: the fewest whole increments that make it and still
            # end at or under the level (the second review of #356: 3 dB under the level, a 0.75 dB card went over
            # the level by 7.5 dB though 1.5 dB fitted under it).
            to_gain, to_windows = self._tap_split(self._tap_up(heard, level), gain, windows, over=False,
                                                  least=TAP_MIN_DB, limit=level - heard)
        over = to_gain + to_windows < TAP_MIN_DB - EPS_DB
        if over:
            # At the level, or a plan under it that the endpoint's increments cut below TAP_MIN_DB (the review of
            # #356: one tap of 0.1 dB): the tap raises the level itself by a third of what is left up to the system's
            # top, Windows at 100% with the gain at 0 dB (the owner 2026-12-31, #354). Past the level is allowed here,
            # so the Windows part rounds up to whole increments, never past 100%.
            top = self._top_db() + GAIN_CEIL_DB
            if heard < top - AT_LEVEL_DB:
                to_gain, to_windows = self._tap_split(self._tap_up(heard, top), gain, windows, over=True)
        if to_gain + to_windows <= EPS_DB:
            # Nothing to raise: the gain is at 0 dB and Windows at its top or out of reach here. Said so, with no like.
            return [], 'no_room'
        before, out = self.state(), []
        if restore:
            self._restore_up_gain()
        # Taps are never dropped: a pending step gives way. An up step the page already plays keeps its lowered gain.
        self._cancel_pending('tap', out)
        # The gain first (published before the Windows set), Windows for the rest.
        self.gain_db = min(GAIN_CEIL_DB, self.gain_db + to_gain)
        tap = {'action': None, 'to_gain': to_gain, 'to_windows': to_windows, 'windows': windows, 'gain': self.gain_db,
               'moment': self._moment_now(now), 'at': now, 'last': True, 'over': over}
        if over:
            # R5: the gain's part is heard now, so it raises the level now; the Windows part only once it landed.
            self._tap_level(tap, windows + self.gain_db, out)
        if to_windows > 0:
            # The like waits for the set's result: it records only what landed (the eleventh review of #282).
            tap['action'] = SetWindows(self.windows_db + to_windows, self.windows_db, 'tap')
            out.append(tap['action'])
            out.append(Log('tap', {'to_gain_db': to_gain, 'to_windows_db': to_windows, 'like': 'awaits the set'}))
            self._tap = tap
        else:
            self._tap_like(tap, 0.0, out)
        # Always a Publish, before the set: the page plays the tap's gain first (with the gain at 0 dB, it says so).
        return self._finish(before, out, always=True), 'raised'

    def _tap_like(self, tap, landed, out) -> bool:
        """R5: the tap's like, of what it raised: the gain's part and the Windows part that landed. Nothing raised in
        total: no like and no raise time. Returns whether it liked."""
        raised = tap['to_gain'] + landed
        if raised <= EPS_DB:
            return False
        windows = tap['windows'] + landed
        if tap['over'] and landed > EPS_DB:
            self._tap_level(tap, windows + tap['gain'], out)
        out.append(Like('key', tap['moment'], raised, windows, tap['gain'], windows + tap['gain']))
        self.raise_times.append(tap['at'])
        out.append(Log('like', {'source': 'key', 'net_db': raised, 'to_gain_db': tap['to_gain'],
                                'to_windows_db': landed}))
        return True

    def _tap_up(self, heard: float, top: float) -> float:
        """R5: how far a tap raises what is heard toward top: a third of the loudness left up to it (the owner
        2026-12-08 and 2026-12-31), or all of it when that third is under TAP_MIN_DB and could not be heard (#354).
        Never past top."""
        r = 10 ** ((heard - top) / 20)
        third = min(top - heard, top + 20 * math.log10(r + (1 - r) / 3) - heard)
        return top - heard if third < TAP_MIN_DB else third

    def _tap_split(self, up: float, gain: float, windows: float, over: bool, least: float = 0.0,
                   limit: float = 0.0) -> tuple[float, float]:
        """R5: the gain first up to 0 dB, Windows for the rest: none for audio elsewhere, Windows at 100% or a set
        waiting for its read-back. Under the level the Windows part snaps down to whole increments of the endpoint
        (a tap never ends past the level); when that leaves the tap under least in all, it takes the fewest whole
        increments that make least, if the tap then still raises at most limit. Over the level (over: the tap raises
        the level) it rounds up, never past 100%."""
        # Up to 0 dB exactly when the raise reaches it (float noise must not leave the gain a hair under 0 dB).
        to_gain = max(0.0, -gain if up >= -gain - 1e-9 else up)
        to_windows = up - to_gain
        if not self.routed or self.windows_pct >= 100 or self.readback is not None:
            return to_gain, 0.0
        room = self._top_db() - windows
        if over:
            inc = self.inc_db
            if inc > 0:
                to_windows = math.ceil(to_windows / inc - 1e-9) * inc
            to_windows = min(to_windows, room)
        else:
            to_windows = self._snap(min(to_windows, room))
            inc = self.inc_db
            if least > to_gain + to_windows + EPS_DB and inc > 0:
                need = math.ceil((least - to_gain) / inc - 1e-9) * inc
                if need <= min(limit - to_gain, room) + 1e-9:
                    to_windows = need
        return to_gain, (to_windows if to_windows > EPS_DB else 0.0)

    def _top_db(self) -> float:
        """Windows' 100% in dB: the endpoint's range top, or Windows itself while it reads 100%, else TOP_DB."""
        if self.top_db is not None:
            return self.top_db
        if self.windows_pct is not None and self.windows_pct >= 100 and self.windows_db is not None:
            return self.windows_db
        return TOP_DB

    def _tap_level(self, tap, heard: float, out) -> None:
        """R5: a tap at the level raised what is heard to heard: that is the level now (the owner 2026-12-31, #354).
        Inside an open gesture it is the gesture's (R3: a later lowering of the listener's in it sets a lower one); a
        gesture whose last change came after the tap leaves it to the listener."""
        gesture = self.gesture
        if gesture is not None:
            if gesture['last_at'] > tap['at']:
                return
            level = self._gesture_level(gesture)
            if level is None or heard > level + EPS_DB:
                gesture['tap_level'], gesture['tap_after'] = heard, None
                out.append(Log('level', {'from_db': level, 'to_db': heard, 'by': 'tap', 'in_gesture': True}))
            return
        level = self.level_db
        if level is None or heard > level + EPS_DB:
            self.levels[self._key] = heard
            if not self.lead:
                # While following (the set's wait ended at follow(), its first known reading came before the next lead
                # entry): the next lead entry keeps this level as it keeps one follow() settled, while the new page's
                # store still holds the level from before (the third review of #356).
                prev = self._follow_level
                was = prev['was'] if prev is not None and prev['key'] == self._key else level
                self._follow_level = {'key': self._key, 'was': was, 'level': heard}
            out.append(Log('level', {'from_db': level, 'to_db': heard, 'by': 'tap'}))

    def _tap_result(self, action, landed, out) -> None:
        """R5: what a tap's Windows part did, once its set's result or read-back says (landed: how far Windows rose
        from the basis; None: nobody saw). Its like counts the part that landed, at most the part asked, and the last
        tap's `tap_said` becomes 'no_room' when nothing it could see rose in total (a set nobody saw land may still
        have raised Windows by about the part asked; see key_up)."""
        tap = self._tap
        if tap is None or action is None or action != tap['action']:
            return
        self._tap = None
        part = 0.0 if landed is None else max(0.0, min(tap['to_windows'], landed))
        liked = self._tap_like(tap, part, out)
        out.append(Log('tap', {'windows_landed_db': part, 'said': 'raised' if liked else 'no_room'}))
        if tap['last']:
            self.tap_said = 'raised' if liked else 'no_room'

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
        if self._swap is not None and now - self._page_at >= SOUNDING_STALE_MS:
            # The same for a page swap: no new page has reported for 15 s, so the music no longer may sound (R7), and a
            # change made during the swap was made in silence (R3).
            self._end_swap(False)
        if self._swap is not None and not self.lead and now - self._swap_at >= SOUNDING_STALE_MS:
            # The swap's heard belongs to an in-place swap: with no lead entry 15 s after follow() it ends, whatever
            # reports come while following. Kept through a long follow, it kept a Windows raise made while nobody led
            # from coming off at the next lead entry (the eighth review of #282).
            self._end_swap(False)
        self._pending_tick(now, out)
        if self.hold is not None:
            if now - self.hold['last_repeat'] > HOLD_LEASE_MS:
                self.hold = None                 # R6: the keys stopped repeating; a backlog never lowers on its own
                out.append(Log('hold', {'ended': 'lease'}))
            elif not self._has_set(out):
                self._hold_step(now, out)
        self._settle(now, out)
        if self.lead and not self.audible:
            # R7. While Windows is unknown, with Windows as the flow planned it, but only while the flow knows
            # the music is silent (not sounding, or muted): music that may sound is not clamped, so nothing is heard.
            # After an in-place page swap, before the new page's first report, heard from before the swap stays, and
            # so does heard right after a change made during it.
            self._clamp('silence', out, last_known=not self.sounding or self.muted, kept=self._swap_kept())
        self._first_look(out)
        self._drain(now, out)
        if not self._has_set(out):
            self._return_step(now, out)
        return self._finish(before, out)

    # ---- the rules ----

    def _moved(self, action, after_db, after_pct, now, out, readback=False) -> None:
        """A set landed at after_db: 'moved', or the read-back of an 'unknown' one. A step's or a tap's move is the
        flow's own, never the listener's (R1, R4); a hold step's is the listener's (R6). A read-back re-baselines: the
        listener may have moved Windows too between the set and the reading, so heard must end no higher than planned
        and nothing of theirs may be undone. It gives no gain back, it teaches nothing about the endpoint, and the gain
        makes up a down step only up to what it asked plus one rounding; the rest just leaves the music quieter."""
        kind = action.kind
        if kind == 'hold' or not _finite(after_db):
            # R6: a hold step is the listener's own lowering, so it opens or extends a gesture from where Windows was.
            self._windows_read(after_db, after_pct, self.muted, now, 'key', out, own=kind != 'hold',
                               target=getattr(action, 'target_db', None))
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
        gain_was = self.gain_db
        if kind == 'step_down':
            # R4 down: Windows went first; the gain makes up all it gave, as far as its room to 0 dB allows, and a rise
            # read back instead comes off it. Rounding further down is the flow's own move too: booked as the
            # listener's lowering it would sink the level with nobody touching anything. A read-back makes up at most
            # what was asked plus one rounding: more may be the listener's lowering, and making it up would undo it.
            # Beyond that, and beyond the room, the music only gets quieter, and the level stays.
            rise = min(gave, want + self._rounding_db(basis, after_db, after_pct)) if readback else gave
            self.gain_db = max(GAIN_FLOOR_DB, min(GAIN_CEIL_DB, self.gain_db + rise))
            if gave > self.gain_db - gain_was + EPS_DB:
                out.append(Log('quieter', {'kind': kind, 'by_db': gave - (self.gain_db - gain_was)}))
            self.pending = {'kind': 'down', 'phase': 'await_apply', 'target_gain': self.gain_db, 'want': want,
                            'deadline': now + ACK_TIMEOUT_MS, 'ready_at': None}
        elif kind == 'step_up':
            if excess > EPS_DB:
                # Overshoot: Windows gave more than asked, so the gain drops by the excess (R1).
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - excess)
            elif not readback:
                # R4 up: the gain back by what Windows did not give, never more than the step took and never above
                # 0 dB. A 'moved' below the basis (the listener lowered Windows inside the owner's compare-and-set)
                # gives back only what the step took, so that lowering stays. Not at a read-back: a reading short of
                # the target may be the listener's lowering, and giving the gain back would undo it.
                self.gain_db = min(GAIN_CEIL_DB, self.gain_db + min(want, max(0.0, want - gave)))
            self.pending = None
            if self.gain_db > gain_was + EPS_DB:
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
            if not readback and (gave > want + EPS_DB or self._eff_here() > 0):
                # R4: the endpoint rounds coarser than it reports (a whole percent, say, with no increment). From the
                # first step that moved more than it asked, every step measures one endpoint step where it landed, so
                # the next down step asks for whole such steps and never for less than the endpoint will move. Measured
                # anew each time, not kept as a maximum: a point is larger in dB at low percent than near 50%.
                point = self._point_db(basis, after_db, after_pct)
                if point is not None:
                    self.eff_inc_db, self.eff_at_db = point, float(after_db)
            out.append(Log('step', {'kind': kind, 'want_db': want, 'gave_db': gave, 'gain_db': self.gain_db}))
        # Windows is where the flow's own move put it; none of it is the listener's.
        self.windows_db = float(after_db)
        self.windows_pct = float(after_pct) if _finite(after_pct) else None

    def _point_db(self, basis_db, db, pct) -> float | None:
        """One percent point in dB, measured from the reading before the set and this one; None when no percent says."""
        if _finite(pct) and self.windows_pct is not None and abs(pct - self.windows_pct) > 1e-6:
            return abs(db - basis_db) / abs(pct - self.windows_pct)
        return None

    def _rounding_db(self, basis_db, db, pct) -> float:
        """How far the endpoint may round a set: its increment, or one percent point when it reports none, or
        MAX_INC_FOR_RETURN_DB with no percent to measure by."""
        if self.inc_db > 0:
            return self.inc_db
        point = self._point_db(basis_db, db, pct)
        return MAX_INC_FOR_RETURN_DB if point is None else point

    def _eff_here(self) -> float:
        """R4: the endpoint step a return step measured, while Windows is still where that step left it; else 0.0."""
        if self.eff_at_db is None or self.windows_db is None or abs(self.windows_db - self.eff_at_db) > EPS_DB:
            return 0.0
        return self.eff_inc_db

    def _windows_read(self, db, pct, muted, now, source, out, own=False, target=None) -> None:
        """R3: while leading, a Windows change the flow did not make is the listener's gesture. With db unknown, `own`
        says that the flow's own SetWindows went through and nobody read where it landed, and `target` is where that
        set asked Windows to go."""
        if not _finite(db):
            # Windows is unknown (the adapter is failing). A pending step ends, but an open gesture stays: a failed
            # read is no change, and dropping the gesture would let the clamp at the next reading take back what the
            # listener set while the music sounded (the fifth review of #282). The last known Windows dB stays for
            # that reading; a second failure keeps the first one's, own flag included.
            if self.pending is not None:
                out.append(Log('cancel', {'why': 'windows unknown'}))
            # A failed read knows nothing about mute (#284's adapter sends False, since GetMute fails with the volume
            # read): it keeps the last mute state known, and its own can only add a mute. Taken as an unmute, a raise
            # seen while muted counted as heard, nothing clamped it, and it sounded 6 dB over the level after the
            # unmute (the seventh review of #282).
            self.muted = self.muted or bool(muted)
            # R7 before Windows is forgotten: while the music is silent, the clamp the next tick would have made comes
            # now, with the last Windows known. Otherwise a raise the flow saw in silence would sound when the music
            # starts while Windows is unknown (the sixth review of #282).
            if self.lead and not self.audible:
                self._clamp('silence', out, last_known=not self.sounding or self.muted, kept=self._swap_kept())
            if self.windows_db is not None:
                self._gap = {'db': self.windows_db, 'own': own, 'target': target}
            self.windows_db = self.windows_pct = None
            self.pending = self.readback = None
            return
        db = float(db)
        gap, self._gap = self._gap, None
        # R7 at the first known reading takes off only what rose while Windows was unknown: heard as the flow planned
        # it, with the gain now, stays. That is the last Windows known after a plain failed read, and the target of the
        # flow's own set that went through unseen (up or down; the seventh review of #282): from the last Windows
        # known, a step_up's own raise counted as risen and came off with older excess. Older excess (a raise too
        # small to set the level, a gain held at its floor) is the silence clamp's, which is never heard (the sixth
        # review of #282).
        kept = None
        if gap is not None and self.gain_db is not None:
            kept = (gap['db'] if gap['target'] is None else gap['target']) + self.gain_db
        tap = gap.get('tap') if gap is not None else None
        if tap is not None:
            # R5: a tap at the level whose set nobody saw land: this reading shows how far its Windows part rose, and
            # that raises the level, as its read-back would have (the review of #356: kept heard as planned, it played
            # over the level in force and came off at the next pause). Also while following: the next lead entry
            # takes the flow's own levels after a page swap.
            landed = max(0.0, min(tap['to_windows'], db - tap['action'].basis_db))
            if landed > EPS_DB:
                self._tap_level(tap, tap['windows'] + landed + tap['gain'], out)
        late = False
        if self.windows_db is None:
            if self.gesture is not None and gap is not None and not gap['own']:
                # R3: a failed read inside an open gesture, and the flow made no Windows set since (none while
                # Windows is unknown, and a hold step is the listener's own, R6): all that moved is the listener's,
                # so this reading is the gesture's next change, judged against the last known Windows as a late
                # reading is. The clamp below then has the level this gesture will set as its ceiling.
                self.windows_db, late = gap['db'], True
            else:
                # R7: Windows was unknown (a failed read, an 'unknown' set whose read-back failed too, follow() during
                # a wait, a device with no reading). This reading is a new baseline, not the listener's change, and
                # while leading it clamps as a device change does: whatever moved Windows while the flow could not see
                # it never comes back as louder music (the fourth review of #282). An open gesture stays; its start
                # moves by all that moved meanwhile, as at a tap's read-back, so the flow's own unseen set (and what
                # the listener did in its window) is not counted, and the clamp's ceiling is the level it will set.
                if self.gesture is not None and gap is not None:
                    self.gesture['start_db'] += db - gap['db']
                self.windows_db = db
                self.windows_pct = float(pct) if _finite(pct) else None
                self.muted = bool(muted)
                # R7: after follow() ended a set's wait, heard as the flow planned it stays only while the music may
                # sound, whichever reports came since: older excess waits for the next silence (the ninth review of
                # #282: 0.8 dB came off at this reading while the music played; the tenth: a report right after the
                # lead entry ended the swap's heard, and 1.3 dB came off). While the music is known silent it clamps
                # to the level at once.
                if gap is not None and gap.get('follow') and not self._may_sound():
                    kept = None
                self._clamp('windows known', out, kept=kept)
                return
        if self.lead and abs(db - self.windows_db) > EPS_DB:
            heard_now = self.sounding and not muted
            opened = self.gesture is None
            if opened:
                self.gesture = {'start_db': self.windows_db, 'last_at': now, 'sounded': False, 'heard': None,
                                'maybe': None, 'moment': self._moment_now(now), 'source': source, 'tap_level': None,
                                'tap_after': None}
            self.gesture['last_at'] = now
            record = {'net_db': db - self.gesture['start_db'], 'windows_db': db, 'gain_db': self.gain_db,
                      'heard_db': db + self.gain_db}
            if heard_now:
                # R3: what the listener heard right after their last change while the music sounded decides the
                # gesture. A change made after it in silence just moves Windows, so it does not touch this record.
                self.gesture['sounded'] = True
                self.gesture['heard'] = record
                # R5: after a tap that raised the level in this gesture, this change of the listener's is judged
                # from that level: a lowering sets a lower one, anything else keeps it (a change during a page swap
                # below as well, once its report says the music sounds).
                if self.gesture['tap_level'] is not None:
                    self.gesture['tap_after'] = 'heard'
            elif not muted and self._swap is not None:
                # R3: during an in-place page swap, before the new page's first report, nobody knows whether the music
                # sounds. The change waits for that report (see _end_swap); meanwhile the gesture does not settle and
                # the silence clamps keep it (the eighth review of #282: taken as silent, a raise to 40% was lost and
                # the next tick took 3.8 dB off while the music played).
                self.gesture['maybe'] = record
                if self.gesture['tap_level'] is not None and self.gesture['tap_after'] != 'heard':
                    self.gesture['tap_after'] = 'maybe'
            if self.pending is not None and self.pending['phase'] == 'await_page':
                # The listener comes first: an up step still waiting for the page is dropped, its gain stays lower.
                self.pending = None
                out.append(Log('cancel', {'why': 'listener'}))
        rose = db > self.windows_db + EPS_DB
        self.windows_db = db
        self.windows_pct = float(pct) if _finite(pct) else None
        self.muted = bool(muted)
        if late:
            # R7 at the first known reading, after the gesture took this change.
            self._clamp('windows known', out, kept=kept)
        elif rose and self.lead and not self.audible:
            # R7 at a Windows raise made in silence, at its reading: the clamp the next tick would make, with the same
            # ceiling (the level the gesture will set, a page swap's heard), so no Publish carries that raise unclamped,
            # which a worker restart right after it would keep as heard (the eleventh review of #282).
            self._clamp('silence', out, kept=self._swap_kept())

    @staticmethod
    def _record(gesture, maybe=False) -> dict | None:
        """R3: a gesture's record of its last change while the music sounded. maybe: with none yet, the last change
        made during an in-place page swap, which waits for the new page's first report (the clamps keep it)."""
        if gesture is None:
            return None
        if gesture['heard'] is None and maybe:
            return gesture['maybe']
        return gesture['heard']

    @staticmethod
    def _verdict(record) -> str | None:
        """R3: what a gesture says by its record: 'raise', 'lower' or None (too small, or no sound at any moment of
        it; the owner 2026-12-29, #104)."""
        if record is None:
            return None
        if record['net_db'] >= RAISE_DB:
            return 'raise'
        if record['net_db'] <= -LOWER_DB:
            return 'lower'
        return None

    def _gesture_level(self, gesture, maybe=False) -> float | None:
        """R3: the level once this gesture settles (maybe: if a change waiting for a page swap's first report turns
        out sounded). A raise never lowers it (the owner 2026-12-30, #104)."""
        record = self._record(gesture, maybe)
        verdict, level = self._verdict(record), self.level_db
        if verdict == 'raise':
            heard = record['heard_db']
            level = heard if level is None else max(level, heard)
        elif verdict == 'lower':
            level = record['heard_db']
        # R5: a tap at the level made during this gesture raised it. A change of the listener's after the tap is judged
        # from there: one that leaves heard lower than the tap's level by LOWER_DB is a lowering, and what was heard
        # after it is the level; anything else keeps the tap's level (or a higher raise). The second review of #356:
        # judged from the gesture's start, a small change after the tap fell back to the level before it, 9 dB under
        # what played.
        tapped = gesture.get('tap_level') if gesture is not None else None
        if tapped is not None:
            after = gesture['tap_after']
            later = gesture['heard'] if after == 'heard' else gesture['maybe'] if after == 'maybe' and maybe else None
            if later is not None and later['heard_db'] <= tapped - LOWER_DB:
                level = later['heard_db']
            else:
                level = tapped if level is None else max(level, tapped)
        return level

    def _settle(self, now, out, why='quiet') -> None:
        """R3: a gesture with no change for SETTLE_MS is done (or ends with the lead or the device); its record
        decides. Not for quiet while a failed read left Windows unknown: the listener may be moving Windows unseen,
        and the first known reading is that gesture's next change, so the settle comes SETTLE_MS after it. Not for
        quiet either while a change made during an in-place page swap waits for the new page's first report; follow(),
        adopt() and device() settle it with that change counted as made in silence."""
        gesture = self.gesture
        if gesture is None or (why == 'quiet' and (now - gesture['last_at'] < SETTLE_MS or self.windows_db is None)):
            return
        if why == 'quiet' and gesture['maybe'] is not None:
            return                        # R3: the first report after the swap says whether the change sounded
        self.gesture = None
        record = gesture['heard']
        level, verdict = self.level_db, self._verdict(record)
        if record is not None:
            net = record['net_db']
        else:
            # follow(), adopt() or device() may end a gesture while a failed read left Windows unknown.
            net = None if self.windows_db is None else self.windows_db - gesture['start_db']
        out.append(Log('settle', {'why': why, 'sounded': record is not None, 'net_db': net}))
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

    def _clamp(self, why, out, last_known=False, kept=None) -> None:
        """R7: what is heard is at most the level, by the gain alone; while a gesture is open, at most the level it
        will set (R3), so a raise made while the music sounded is not taken back before it settles. Windows itself is
        left where it is. last_known: while Windows is unknown, clamp with Windows as the flow planned it (the last
        Windows known, or the target of the flow's own set that went through unseen; without either, no clamp then).
        kept: heard at or under this stays even over the level (the first known reading after a failed read takes off
        only what rose meanwhile; an in-place page swap takes off nothing heard before it, nor what a change during it
        left heard; a re-adopt takes off nothing heard before it)."""
        windows = self.windows_db
        if windows is None and last_known:
            windows = self._planned_windows()
        if not self.lead or windows is None or self.gain_db is None:
            return
        # A change made during an in-place page swap counts here until the new page's first report says whether it
        # sounded (R3): no silence clamp takes it off meanwhile (the eighth review of #282).
        ceiling = self._gesture_level(self.gesture, maybe=True)
        if ceiling is None:
            return
        if kept is not None:
            ceiling = max(ceiling, kept)
        gain = max(GAIN_FLOOR_DB, min(self.gain_db, ceiling - windows))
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
        # The endpoint's increment, or the larger step the last step measured where Windows still is: each down step
        # is whole such steps, and none is taken while the gain's room is smaller than one. Asked for less, an endpoint
        # that rounds coarser than it reports moves a whole step anyway, and beyond the gain's room that only makes the
        # music quieter. A step larger than MAX_INC_FOR_RETURN_DB would be heard, so none is taken while the step here
        # is that large; once Windows is elsewhere (the listener moved it), the return starts afresh.
        inc = max(self.inc_db, self._eff_here())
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
        db = self.windows_db
        if off > 0:
            # Down: Windows first; set_result raises the gain by what Windows gave, so the gain's room to 0 dB caps it.
            want = self._snap(min(max(size, inc), -self.gain_db), inc)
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
            # Whole reported increments only: the gain's room down to -40 dB is never short, and whole steps measured
            # lower down are more than whole steps here, so an endpoint that rounds up would move one more and be heard
            # until the page plays the gain that takes it off (the third review of #282).
            want = self._snap(min(max(size, self.inc_db), self.gain_db - GAIN_FLOOR_DB))
            if want > EPS_DB:
                self.gain_db = max(GAIN_FLOOR_DB, self.gain_db - want)      # no float noise below the floor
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

    def _restore_up_gain(self) -> None:
        # R4: an up step that does not happen gives back the gain it took first. While it is pending, only the drain
        # and the clamp move the gain (both down), so this never goes above where it was before the step.
        if self.pending is not None and self.pending['kind'] == 'up':
            self.gain_db += self.pending['want']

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
