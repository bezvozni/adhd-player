"""The volume owner: one thread in the worker that alone reads and sets the Windows volume (ADR-0009, #285).

The thread runs every volume rule through `volume.flow` and carries out what the flow asks with the Endpoint of
`desktop/windows/volume.py`, which it creates and uses on this thread only. Everything reaches it through one queue,
in one order: the Endpoint's change events, the page's reports, the keys' commands and the HTTP routes' reads. A
request thread never touches COM or the flow; it queues an item and waits for the answer, or answers from the state
the thread last published.

What it promises the flow (volume/flow.py's contract):
- the actions of an input are performed in list order, at most one Windows set per list, and the set's `set_result`
  comes before any other input; the actions after the set come after it;
- after a set whose outcome is 'unknown' it reads Windows again at once, after a reacquire, and sends that reading by
  the device rule before any other input;
- after every reacquire it compares the Endpoint's device id with the one it had: a new id goes to `device()`, never
  to `reading()`;
- 'changed' carries the mute read with it;
- a change event is only a reason to read: the event's own volume is never the reading;
- `page()` gets the reports of the active page only, and `adopt()` and `follow()` come only when the lead changes;
- the first `adopt()` of its flow says `restarted=True`, because the page may have played on under an earlier worker,
  and every adopt() gets the store's `windowsDb` and `deviceId`, which that restart counts by (see _enter);
- a tap is answered with the flow's `tap_said` once key_up's actions are done (its Windows set, that set's
  `set_result` and, after 'unknown', the read-back), so a Windows part that did not land is never answered 'raised';
- a hold's `volcancel` is answered with `steps`, how many of that hold's sets moved Windows, for the keys' log (#340).

When it leads. The page that page_bus counts as active leads the volume when its latest report says protocol 2, it
is not leaving, and its generation has not been replaced. Otherwise the owner follows: an older page runs its own
flow, a tap goes to that page, and its GET, wait and POST of /api/volume go through this thread. A hold of the
volume key lowers Windows in both modes, because this thread is the only writer. When the lead page says it leaves
while it stays active (its code swaps in place), the flow keeps leading until the new generation's first report, for
SWAP_PARK_MS at most, with no tick meanwhile (so no automatic Windows set the new code might not make up); that report
then brings follow(), adopt() and page() in one step, in that order, and the lead entry takes the flow's own levels,
raises and drain time, which are newer than the page's store. Before the worker exits for a restart, retire() settles
an open gesture and the owner follows to the end; unretire() undoes it when the restart does not go ahead.

Off Windows (portable) there is no Windows volume: the flow gets a virtual device at 0 dB and 100% whose audio is
never routed there, so the gain alone drains and rises, and the published state says `system: false`.

The clock: the flow counts monotonic milliseconds; the page and its store count wall milliseconds (Date.now()). The
owner converts at both ends.

Diagnosis: cache/volume.log, one JSON line per decision, capped at LOG_MAX_BYTES with one older file beside it.
It holds track ids, so it stays on the PC.

This module imports only the standard library and volume.flow at load; music.py's rule for modules it imports holds.
"""

from __future__ import annotations

import json
import math
import os
import queue
import re
import secrets
import sys
import threading
import time
from collections import deque
from pathlib import Path

from volume import flow as F

PROTOCOL = 2                      # the page protocol the owner leads
COMMANDS = ('volup', 'voldown', 'volcancel')
TICK_MS = 250                     # flow.tick and the lead check
SANITY_MS = 5_000                 # a plain read even with no event, in both modes
BROWSER_MS = 5_000                # browser_session_active() while the music sounds ...
BROWSER_RECHECK_MS = 1_000        # ... and this soon again after it said the audio plays elsewhere ...
BROWSER_START_MS = 250            # ... or this soon while the music started less than ROUTED_GRACE_MS ago
ROUTED_GRACE_MS = 1_000           # the browser's audio session can become active this long after the music starts
SWAP_PARK_MS = 1_000              # an in-place page swap: the lead waits this long for the new generation, and so
#                                   does a tap that comes once the owner follows
DEVICE_QUIET_MS = 300             # reacquire this long after the last device event
REACQUIRE_MS = 500                # back-off after a failed read or reacquire, doubling ...
REACQUIRE_MAX_MS = 30_000         # ... up to this
ENDPOINT_RETRY_MS = 30_000        # build the Endpoint again after it failed to build
STATE_WAIT_S = 10                 # the state long poll
CMD_WAIT_S = 2                    # /api/cmd waits this long for the owner thread to begin a command
READ_WAIT_S = 1                   # GET /api/volume waits this long for a fresh read
SET_WAIT_S = 3                    # POST /api/volume (follow mode) waits this long for the set
CLAIMED_WAIT_S = 30               # ... and either waits for the answer, up to this, once the owner thread has begun
#                                   it (a bound for a hung owner thread only: the keys give up sooner)
RETIRE_WAIT_S = 0.5               # retire() waits this long for the owner thread
ENDED_HOLDS = 16                  # hold ids kept as ended
LEFT_GENS = 4                     # page generations kept as left, per page
REPORT_KEEP_MS = 60_000           # the report of a page that is not active is dropped after this
LOG_MAX_BYTES = 2 * 1024 * 1024   # cache/volume.log moves to volume.log.1 at this size
MAX_NESTED_READBACKS = 3          # a guard only: no read-back today asks for a set (see _readback_after_unknown)
LIKE_PCT_DB = 0.05                # a like row's percent is that of a reading within this of the like's Windows dB

PID = re.compile(r'[A-Za-z0-9_-]{1,80}')
GEN = re.compile(r'[A-Za-z0-9_-]{1,40}')
HOLD = re.compile(r'[A-Za-z0-9_.-]{1,40}')
STORE_LEVELS = 64
STORE_RAISES = 1000
TEXT_MAX = 200

_running = None


class BadRequest(ValueError):
    """A page report or a volume command the owner refuses (the route answers 400)."""


def running():
    """The owner that runs in this process, or None."""
    return _running


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# ---- what the routes accept ----

def parse_report(body) -> dict:
    """POST /api/volume/page: the page's report, cleaned. Wrong top-level types raise BadRequest; the store, which
    comes from localStorage written by any generation of the page, is cleaned instead of refused."""
    if not isinstance(body, dict):
        raise BadRequest('report must be a JSON object')
    pid, gen = body.get('pid'), body.get('gen')
    if not isinstance(pid, str) or not PID.fullmatch(pid):
        raise BadRequest('invalid player id')
    if not isinstance(gen, str) or not GEN.fullmatch(gen):
        raise BadRequest('invalid generation')
    protocol = body.get('protocol')
    if not _whole(protocol):
        raise BadRequest('protocol must be a whole number')
    leaving = body.get('leaving', False)
    if not isinstance(leaving, bool):
        raise BadRequest('leaving must be true or false')
    sounding = body.get('sounding')
    if not isinstance(sounding, bool):
        raise BadRequest('sounding must be true or false')
    applied = body.get('appliedGainDb')
    if applied is not None and not _finite(applied):
        raise BadRequest('appliedGainDb must be a finite number or null')
    return {'pid': pid, 'gen': gen, 'protocol': protocol, 'leaving': leaving, 'sounding': sounding,
            'appliedGainDb': None if applied is None else float(applied),
            'moment': _parse_moment(body.get('moment')), 'store': _clean_store(body.get('store'))}


def _parse_moment(moment):
    if moment is None:
        return None
    if not isinstance(moment, dict):
        raise BadRequest('moment must be an object or null')
    video, queue_id = moment.get('videoId'), moment.get('queue_id')
    pos, at, playing = moment.get('pos'), moment.get('at'), moment.get('playing', False)
    if not isinstance(video, str) or len(video) > TEXT_MAX:
        raise BadRequest('moment.videoId must be a string')
    if not (queue_id is None or _whole(queue_id) or (isinstance(queue_id, str) and len(queue_id) <= 80)):
        raise BadRequest('moment.queue_id must be a whole number, a short string or null')
    if not (pos is None or (_finite(pos) and pos >= 0)):
        raise BadRequest('moment.pos must be a finite number from 0, or null')
    if not (at is None or _finite(at)):
        raise BadRequest('moment.at must be a finite number or null')
    if not isinstance(playing, bool):
        raise BadRequest('moment.playing must be true or false')
    return {'videoId': video, 'queue_id': queue_id, 'pos': None if pos is None else float(pos),
            'at': None if at is None else float(at), 'playing': playing}


def _clean_store(store):
    """The page's stored volume values, with everything that is not a finite number of the right kind dropped."""
    if not isinstance(store, dict):
        return None
    clean = {}
    for key in ('gainDb', 'ceilingDb', 'lastDrainAt', 'windowsDb'):
        if _finite(store.get(key)):
            clean[key] = float(store[key])
    levels = store.get('levels')
    if isinstance(levels, dict):
        kept = {}
        for key, value in levels.items():
            if len(kept) >= STORE_LEVELS:
                break
            if isinstance(key, str) and len(key) <= TEXT_MAX and _finite(value):
                kept[key] = float(value)
        clean['levels'] = kept
    times = store.get('raiseTimes')
    if isinstance(times, list):
        clean['raiseTimes'] = [float(t) for t in times if _finite(t)][-STORE_RAISES:]
    device = store.get('deviceId')
    if isinstance(device, str) and len(device) <= TEXT_MAX:
        clean['deviceId'] = device
    return clean


def _parse_hold(body):
    hold = body.get('hold')
    if _whole(hold) and 0 <= hold < 2 ** 63:
        return hold
    if isinstance(hold, str) and HOLD.fullmatch(hold):
        return hold
    raise BadRequest('hold must be a whole number from 0 or a short id')


def parse_command(body) -> dict:
    """POST /api/cmd for the owner: {"cmd": "volup"}, {"cmd": "voldown", "hold": id, "n": k} or
    {"cmd": "volcancel", "hold": id}. Hold ids are compared only for equality (never by size)."""
    if not isinstance(body, dict) or body.get('cmd') not in COMMANDS:
        raise BadRequest('not a volume command')
    cmd = body['cmd']
    if cmd == 'volup':
        return {'cmd': cmd}
    hold = _parse_hold(body)
    if cmd == 'volcancel':
        return {'cmd': cmd, 'hold': hold}
    n = body.get('n')
    if n is not None and not (_whole(n) and n >= 0):
        raise BadRequest('n must be a whole number from 0')
    return {'cmd': cmd, 'hold': hold, 'n': n}


# ---- the owner ----

class _Box:
    """One request thread waiting for the owner thread's answer. The two threads hand it over under a lock: the owner
    thread claims it before it acts, and the request thread gives up only on a box nobody claimed. So a request that
    answered "busy" never had its command carried out, and one that was carried out gets its real answer, unless the
    owner thread takes longer than CLAIMED_WAIT_S over it (hung: the answer then says it is still at it)."""
    __slots__ = ('done', 'answer', 'abandoned', 'claimed', 'at', '_lock')

    def __init__(self, at):
        self.done = threading.Event()
        self.answer = None
        self.abandoned = False
        self.claimed = False
        self.at = at
        self._lock = threading.Lock()

    def claim(self) -> bool:
        """The owner thread, before it acts: False when the request has given up (then nothing is done)."""
        with self._lock:
            if self.abandoned:
                return False
            self.claimed = True
            return True

    def abandon(self) -> bool:
        """The request thread, when its wait is over: False when the owner thread has begun (its answer comes)."""
        with self._lock:
            if self.claimed:
                return False
            self.abandoned = True
            return True

    def give(self, answer):
        self.answer = answer
        self.done.set()


def _monotonic_ms():
    return int(time.monotonic() * 1000)


def _wall_ms():
    return int(time.time() * 1000)


def _round(value, places=3):
    return round(value, places) if _finite(value) else value


class Owner:
    """The owner of the Windows volume. Build it with its dependencies, then start() its thread; tests drive it
    without a thread through _open_endpoint() and pump(now)."""

    def __init__(self, root, *, endpoint_factory, bus, record, legacy=None, clock=None, wall=None, log_path=None):
        self.root = Path(root)
        self._factory = endpoint_factory
        self.portable = endpoint_factory is None
        self.bus = bus
        self._record = record
        self.legacy = legacy
        self._clock = clock or _monotonic_ms
        self._wall = wall or _wall_ms
        self.log_path = Path(log_path) if log_path else self.root / 'cache' / 'volume.log'
        self.log_max_bytes = LOG_MAX_BYTES
        self.state_wait_s, self.cmd_wait_s = STATE_WAIT_S, CMD_WAIT_S
        self.read_wait_s, self.set_wait_s, self.claimed_wait_s = READ_WAIT_S, SET_WAIT_S, CLAIMED_WAIT_S
        self._log_lock = threading.Lock()

        now = self._clock()
        self.flow = F.Flow(now)
        self._restarted = True            # the first adopt() of this flow is a restart's lead entry (see _enter)
        self.events = queue.SimpleQueue()
        self.endpoint = None
        self._device_id = None
        self._reports = {}                # pid -> (report, flow ms received)
        self._left = {}                   # pid -> deque of generations that left or were replaced
        self._lead_pid = self._lead_gen = self._last_lead_pid = None
        self._hold_id = None
        self._hold_steps = None           # [hold id, its hold sets that moved Windows]: the volcancel answers "steps"
        self._ended = deque(maxlen=ENDED_HOLDS)
        self._keys_lower = None           # the hold the keys lower Windows for themselves (no Endpoint when it began)
        self._routed = not self.portable
        self._swap = None                 # what the flow had when it stopped leading a page that comes back as itself:
        #                                   an in-place swap or a retire (see _swap_record)
        self._leaving_at = None           # when the lead page said it leaves while it stays active (see _wait_swap)
        self._retired = False             # retire(): the owner follows from now on, until the process ends
        self._parked = []                 # boxes of taps that wait: an in-place swap, or where the music plays
        self._grace_at = None             # when the music started sounding, or the output changed while it sounded
        #                                   (ROUTED_GRACE_MS)
        self._ready_ticked = None         # the up step's ready time the owner already ticked for
        self._tick_at = now
        self._sanity_at = now + SANITY_MS
        self._browser_at = None
        self._device_at = None
        self._reacquire_at = None
        self._backoff_ms = REACQUIRE_MS
        self._endpoint_retry_at = None
        self._endpoint_failed = False
        self._read_due = None             # {'n', 'own', 'scalar'} of the volume events since the last read
        self._readback_depth = 0

        self._cond = threading.Condition()
        self._boot = secrets.token_hex(4)
        self._token_n = 0
        self._snapshot = None
        self._thread = None
        self._stopping = False
        self._likes = queue.SimpleQueue()
        self._recorder = None
        self._publish()

    # ---- what request threads call (never COM, never the flow) ----

    def snapshot(self) -> dict:
        with self._cond:
            state = dict(self._snapshot)
        state['now'] = self._wall()
        return state

    def wait_state(self, token, timeout=None) -> dict:
        """The published state; with the current token, once it changes or after `timeout` s. An empty token, a token
        of another owner (the worker restarted) or an older one answers at once."""
        timeout = self.state_wait_s if timeout is None else timeout
        end = time.monotonic() + timeout
        with self._cond:
            while token and token == self._snapshot['token'] and not self._stopping:
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
        return self.snapshot()

    def wait_windows(self, seen_db, timeout=10.0) -> dict:
        """GET /api/volume-wait: the Windows volume once its dB differs from `seen_db` by more than 0.01, or after
        `timeout` s. Unknown on either side answers at once."""
        end = time.monotonic() + timeout
        with self._cond:
            while not self._stopping:
                db = self._snapshot['windowsDb']
                if seen_db is None or db is None or abs(db - seen_db) > 0.01:
                    break
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            return self._windows_answer(self._snapshot)

    def page_report(self, report) -> None:
        """A parsed report (parse_report); handled on the owner thread, the page does not wait."""
        self.events.put(('report', report))

    def command(self, parsed):
        """A parsed volume command (parse_command) -> (HTTP status, answer). "Busy" only for a command the owner thread
        never began: one it began is waited for until its answer says what it did. If that takes longer than the keys
        wait for an answer (keys.py ANSWER_S, 4 s), they get none, which says nothing either way; a "busy" (after
        CMD_WAIT_S, within their wait) tells them nothing was done, and they show no label for it."""
        box = _Box(self._clock())
        self.events.put(('cmd', parsed, box))
        if not box.done.wait(self.cmd_wait_s) and box.abandon():
            return 503, {'error': 'volume owner busy', 'volume': 'owner'}
        if not box.done.wait(self.claimed_wait_s):
            return 504, {'error': 'volume owner still at it', 'volume': 'owner', 'begun': True}
        return box.answer

    def fresh_read(self) -> dict:
        """GET /api/volume: {"volume": percent, "db"} read on the owner thread now (the snapshot on a timeout)."""
        box = _Box(self._clock())
        self.events.put(('read', box))
        if box.done.wait(self.read_wait_s) and box.answer is not None:
            return box.answer
        return self._windows_answer(self.snapshot())

    def legacy_set(self, parsed):
        """POST /api/volume from an older page, parsed by volume_events.parse_set -> (answer, set). While the owner
        leads nothing is set (the flow owns Windows then); while it follows the old setter runs on the owner thread
        and the answer is the reading after it."""
        box = _Box(self._clock())
        self.events.put(('legacy_set', parsed, box))
        if not box.done.wait(self.set_wait_s) and box.abandon():
            # Given up before the owner thread began it: it is never set later. The older page moves its gain back
            # for a set that did not happen, so a late set would be an automatic change the page no longer makes up.
            return self._windows_answer(self.snapshot()), False
        # Begun: its answer says whether it set (the older page keeps its gain only then), so it is waited for. The
        # older page's request has no timeout of its own.
        box.done.wait(self.claimed_wait_s)
        if box.done.is_set() and box.answer is not None:
            return box.answer
        return self._windows_answer(self.snapshot()), False

    def retire(self, timeout=RETIRE_WAIT_S) -> bool:
        """Before the worker exits for a restart (updates.restart_worker): the owner settles an open gesture of the
        listener's (follow()) and publishes it, so the page stores the level a raise by hand just set and the next
        owner's lead entry keeps it; then it follows until the process ends. True once the owner thread did it."""
        box = _Box(self._clock())
        self.events.put(('retire', box))
        return box.done.wait(timeout)

    def unretire(self, timeout=RETIRE_WAIT_S) -> bool:
        """The restart did not go ahead (its helper failed to start): the owner leads again as before retire(), from
        the flow's own levels (see _adopt_report). True once the owner thread did it."""
        box = _Box(self._clock())
        self.events.put(('unretire', box))
        return box.done.wait(timeout)

    def older_page(self, why='wait'):
        """GET /api/volume-wait: only a page from before the owner waits there. Queued, never waited for (see
        _older_code)."""
        self.events.put(('older', why))

    @staticmethod
    def _windows_answer(state):
        pct = state.get('windowsPct')
        return {'volume': round(pct) if _finite(pct) else None, 'db': state.get('windowsDb')}

    # ---- the thread ----

    def start(self):
        self._thread = threading.Thread(target=self._run, name='volume-owner', daemon=True)
        self._thread.start()
        return self

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout=5.0):
        """Stop the thread, close the Endpoint on it, stop the recorder; running() forgets this owner."""
        global _running
        self._stopping = True
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self.events.put(('stop',))
            if self._thread is not threading.current_thread():
                self._thread.join(timeout)
        else:
            self._close_endpoint()
        if self._recorder is not None:
            self._likes.put(None)
            self._recorder.join(timeout)
        if _running is self:
            _running = None

    def _run(self):
        try:
            self._open_endpoint(self._clock())
        except Exception as error:      # never: _open_endpoint logs its own failures
            self._log('error', where='open', repr=repr(error)[:500])
        while not self._stopping:
            try:
                wait = max(0, self._next_due() - self._clock()) / 1000
                try:
                    first = [self.events.get(timeout=wait)]
                except queue.Empty:
                    first = []
                self.pump(self._clock(), first)
            except Exception as error:
                self._log('error', where='run', repr=repr(error)[:500])
                time.sleep(0.05)
        parked, self._parked = self._parked, []
        for box in parked:
            self._answer_unhandled(('cmd', {'cmd': 'volup'}, box))
        self._close_endpoint()

    def _close_endpoint(self):
        endpoint, self.endpoint = self.endpoint, None
        if endpoint is not None:
            try:
                endpoint.close()
            except Exception as error:
                self._log('error', where='close', repr=repr(error)[:500])

    def _next_due(self):
        due = [self._tick_at]
        if self.endpoint is not None:
            due.append(self._sanity_at)
        leaving_end = None if self._leaving_at is None else self._leaving_at + SWAP_PARK_MS
        for at in (self._browser_at, self._device_at, self._reacquire_at, self._endpoint_retry_at, self._step_ready(),
                   leaving_end):
            if at is not None:
                due.append(at)
        if self._parked:
            due.append(self._parked[0].at + SWAP_PARK_MS)
        return min(due)

    def _step_ready(self):
        """When an up step the page has acknowledged may set Windows (the flow's ready_at), if the owner has not
        ticked for it yet: the tick comes then, not up to TICK_MS later, so the gain's dip is no longer than it has
        to be (R4)."""
        pending = getattr(self.flow, 'pending', None)
        if not isinstance(pending, dict) or pending.get('phase') != 'await_page':
            return None
        ready = pending.get('ready_at')
        return None if ready is None or ready == self._ready_ticked else ready

    def pump(self, now, first=()):
        """Handle every queued item in order, then the timed duties. Public so a test can drive the owner with a fake
        clock and no thread."""
        batch = list(first)
        while True:
            try:
                batch.append(self.events.get_nowait())
            except queue.Empty:
                break
        for item in batch:
            if self._stopping and item[0] != 'stop':
                self._answer_unhandled(item)
                continue
            if item[0] == 'volume':
                due = self._read_due or {'n': 0, 'own': 0}
                due['n'] += 1
                due['own'] += bool(item[1])
                due['scalar'] = item[2]
                self._read_due = due
                continue
            if self._read_due is not None:
                self._event_read(now)
            try:
                self._handle(item, now)
            except Exception as error:
                # One failing item is logged and answered; the rest of the batch is still handled.
                self._log('error', where=item[0], repr=repr(error)[:500])
                self._answer_unhandled(item, error)
        if self._read_due is not None:
            self._event_read(now)
        if not self._stopping:
            self._due(now)

    def _event_read(self, now):
        """The read that answers the volume events since the last one. A read that raises (a bug: the Endpoint returns
        None for a failure) is logged and loses no other item of the batch."""
        try:
            self._read(now, 'event')
        except Exception as error:
            self._log('error', where='event', repr=repr(error)[:500])

    def _answer_unhandled(self, item, error=None):
        box = item[-1] if item and isinstance(item[-1], _Box) else None
        if box is None or box.done.is_set():
            return
        if item[0] == 'cmd':
            box.give((500 if error else 503, {'error': 'volume owner failed' if error else 'volume owner stopped',
                                             'volume': 'owner'}))
        elif item[0] == 'legacy_set':
            box.give((self._windows_answer(self._snapshot), False))
        else:
            box.give(None)

    def _handle(self, item, now):
        kind = item[0]
        if kind == 'device':
            self._device_at = now + DEVICE_QUIET_MS        # a burst of events: one reacquire after it
            self._log('device_event', device=item[3])
        elif kind == 'report':
            self._on_report(item[1], now)
        elif kind == 'cmd':
            parsed, box = item[1], item[2]
            if not box.claim() or now - box.at > self.cmd_wait_s * 1000:
                self._log('stale_cmd', cmd=parsed.get('cmd'), hold=parsed.get('hold'), waited=now - box.at)
                box.give((503, {'error': 'volume owner busy', 'volume': 'owner'}))
                return
            result = self._on_cmd(parsed, now, box)
            if result is not None:
                self._give_cmd(box, parsed, result)
        elif kind == 'read':
            # The page that speaks protocol 2 never reads this route; an older page's code does.
            self._older_code(now, 'read')
            item[1].give(self._route_read(now))
        elif kind == 'legacy_set':
            parsed, box = item[1], item[2]
            if not box.claim() or now - box.at > self.set_wait_s * 1000:
                # Its request gave up: the older page has moved its gain for this set already, so setting it now
                # would make Windows louder or quieter with nothing to make it up.
                self._log('stale_legacy_set', waited=now - box.at, **{k: _jsonable(v) for k, v in parsed.items()})
                box.give((self._windows_answer(self._snapshot), False))
                return
            self._older_code(now, 'legacy_set')
            box.give(self._on_legacy_set(parsed, now))
        elif kind == 'retire':
            self._retired = True
            self._evaluate_lead(now)
            item[1].give(True)
        elif kind == 'unretire':
            self._retired = False
            self._log('lead', to='unretire')
            self._evaluate_lead(now)
            item[1].give(True)
        elif kind == 'older':
            self._older_code(now, item[1])
        elif kind == 'stop':
            self._stopping = True
        else:
            self._log('error', where='queue', repr=f'unknown item {kind!r}')

    # ---- timed duties ----

    def _due(self, now):
        # Where the page's audio plays is asked before the tick, so the first tick of the music already knows it (R4).
        self._browser_check(now)
        ready = self._step_ready()
        leaving_over = self._leaving_at is not None and now - self._leaving_at >= SWAP_PARK_MS
        if now >= self._tick_at or (ready is not None and now >= ready) or leaving_over:
            self._ready_ticked = ready if ready is not None and now >= ready else self._ready_ticked
            self._tick_at = now + TICK_MS
            if self._leaving_at is not None:
                # The swap wait (_wait_swap): the lead first, which follows once the wait is over. No tick while it
                # still waits: a return step there would lower Windows with a make-up gain that no code plays until
                # the new generation runs (the music dips for that gap), or never (an older page, whose own flow would
                # then take the step for the listener's lowering). A gesture that would settle meanwhile settles at
                # the follow().
                self._evaluate_lead(now)
            if self._leaving_at is None:
                self._input('tick', now)
                self._evaluate_lead(now)
            self._stale_report(now)
            self._prune(now)
        if self._parked and (now - self._parked[0].at >= SWAP_PARK_MS or not self._park_reason(now)):
            self._flush_parked(now)
        endpoint = self.endpoint
        if endpoint is not None and now >= self._sanity_at:
            self._sanity_at = now + SANITY_MS
            if self._device_id is None and self._reacquire_at is None:
                # No output device: look for one, in case the event that brings it was lost.
                self._reacquire(now, 'no device')
            elif self._device_id is not None:
                self._read(now, 'sanity')
        if self._device_at is not None and now >= self._device_at:
            self._device_at = None
            self._reacquire(now, 'device')
        endpoint = self.endpoint
        if endpoint is not None and endpoint.needs_reacquire and self._reacquire_at is None:
            self._reacquire_at = now + self._backoff_ms
        if self._reacquire_at is not None and now >= self._reacquire_at:
            self._reacquire_at = None
            self._reacquire(now, 'retry')
        if self._endpoint_retry_at is not None and now >= self._endpoint_retry_at:
            self._endpoint_retry_at = None
            self._open_endpoint(now)

    def _browser_check(self, now, force=False):
        """Whether the page's audio plays on the controlled endpoint (routed), asked as soon as the music sounds, then
        every BROWSER_MS, and BROWSER_RECHECK_MS after an answer that it plays elsewhere; a device switch and a tap ask
        again at once (force). One False is enough: until the flow knows, every return step would lower an endpoint
        the music does not use and raise the gain it does use (R4), and a False that comes from a session restarting
        at a track change only pauses the return until the next answer. The browser's session becomes active a little
        after the music starts (up to a second on the Windows runner), so within ROUTED_GRACE_MS of a start a False is
        asked again after BROWSER_START_MS, and a tap waits for that answer (see _on_cmd); a switch of the output device
        while the music sounds starts that grace again, as the stream moves to the new device. An unreadable answer
        keeps what was known. A change reaches the flow at once."""
        endpoint = self.endpoint
        if endpoint is None or not self.flow.sounding:
            self._browser_at = self._grace_at = None
            return
        if self._grace_at is None:
            self._grace_at = now
        if not force and self._browser_at is not None and now < self._browser_at:
            return
        answer, before = endpoint.browser_session_active(), self._routed
        if answer is True:
            self._routed = True
        elif answer is False:
            self._routed = False
        if self._routed:
            wait = BROWSER_MS
        else:
            wait = BROWSER_START_MS if self._starting(now) else BROWSER_RECHECK_MS
        self._browser_at = now + wait
        if self._routed != before:
            self._log('routed', routed=self._routed)
            self._push_routed(now)

    def _starting(self, now):
        """Whether the music started sounding, or the output device changed while it sounded, less than
        ROUTED_GRACE_MS ago."""
        return self._grace_at is not None and now - self._grace_at < ROUTED_GRACE_MS

    def _push_routed(self, now):
        """The lead page's last report again, with the routed the owner knows now (the flow learns routed only from
        page()). Only while that page is still the active one: in the pump where page_bus switched pages, the tick's
        lead check comes after this, and the flow takes the active page's reports only."""
        if not self.flow.lead or self._lead_pid is None or self._lead_pid != self._active():
            return
        stored = self._reports.get(self._lead_pid)
        if stored is not None and stored[0]['gen'] == self._lead_gen and not stored[0]['leaving']:
            self._feed(stored[0], stored[1], now)

    def _stale_report(self, now):
        """The flow counts the music as sounding until SOUNDING_STALE_MS after the page() that said so, but a re-feed
        of a stored report (_push_routed, a lead entry) is a page() of its own: a page that stopped reporting (frozen,
        or gone without a word) would count as sounding longer. So the owner ends it by the report's own age."""
        if not self.flow.sounding or self._lead_pid is None:
            return
        stored = self._reports.get(self._lead_pid)
        if (stored is not None and stored[0]['gen'] == self._lead_gen and not stored[0]['leaving']
                and now - stored[1] >= F.SOUNDING_STALE_MS):
            self._feed(stored[0], stored[1], now)       # sounding False: _feed goes by the report's age

    def _prune(self, now):
        active = self._active()
        for pid in [p for p, (_, at) in self._reports.items() if p != active and now - at > REPORT_KEEP_MS]:
            del self._reports[pid]
        for pid in [p for p in self._left if p not in self._reports and p != active]:
            del self._left[pid]

    # ---- the Endpoint ----

    def _open_endpoint(self, now):
        """Create the Endpoint on this thread and give the flow its device. Portable: the virtual device. A failure:
        no device, and another try after ENDPOINT_RETRY_MS."""
        if self.portable:
            self._device_id = 'portable'
            self._input('device', now, 'portable', 0.0, 100.0, False, 0.0)
            return
        try:
            self.endpoint = self._factory(self.events)
        except Exception as error:
            # No Windows volume for now (the audio service is away, COM failed). The owner still answers for the
            # volume, so the keys never become a second writer; it tries again every ENDPOINT_RETRY_MS.
            self.endpoint = None
            self._endpoint_retry_at = now + ENDPOINT_RETRY_MS
            self._log('error', where='endpoint', repr=repr(error)[:500])
            if not self._endpoint_failed:
                self._endpoint_failed = True
                self._device_id = None
                self._input('device', now, None, None, None, False, 0.0)
            return
        self._endpoint_failed = False
        endpoint = self.endpoint
        new = endpoint.device_id()
        reading = endpoint.read() if new is not None else None
        self._log('endpoint', device=new, reading=reading, error=getattr(endpoint, 'last_error', None))
        self._send_device(new, reading, now)
        self._sanity_at = now + SANITY_MS

    def _send_device(self, new, reading, now):
        if new != self._device_id:
            # Where the page's audio plays was asked of the old device: the next pump asks again before its tick, so
            # no return step lowers the new device while the music stays on the old one (R4). The browser's stream
            # moves to the new default output, and its session there may not be active at once: the routed grace
            # starts again, as at the start of the music, so a tap waits for the answer rather than lose its Windows
            # part.
            self._browser_at = None
            if self.flow.sounding and self.endpoint is not None:
                self._grace_at = now
        self._device_id = new
        if new is None:
            self._input('device', now, None, None, None, False, 0.0)
        elif reading is not None:
            self._input('device', now, new, reading[0], reading[1], reading[2], self.endpoint.inc_db,
                        top_db=self.endpoint.top_db)
        else:
            self._input('device', now, new, None, None, False, self.endpoint.inc_db,
                        top_db=self.endpoint.top_db)

    def _read(self, now, why):
        """One read() into flow.reading(); the volume events since the last read are answered by it."""
        events, self._read_due = self._read_due, None
        endpoint = self.endpoint
        if endpoint is None:
            return None
        reading = endpoint.read()
        log = {'why': why}
        if events:
            log['events'] = events
        if reading is None:
            self._input('reading', now, None, None, False, log=log)
            if endpoint.needs_reacquire and self._reacquire_at is None:
                self._reacquire_at = now + self._backoff_ms
        else:
            self._input('reading', now, reading[0], reading[1], reading[2], log=log)
        return reading

    def _reacquire(self, now, why):
        """reacquire(), then the device rule: a new device id goes to device(), the same one to reading()."""
        endpoint = self.endpoint
        if endpoint is None:
            return None
        reading = endpoint.reacquire()
        new = endpoint.device_id()
        self._log('reacquire', why=why, device=new, changed=new != self._device_id, reading=reading,
                  error=getattr(endpoint, 'last_error', None))
        if new != self._device_id:
            self._send_device(new, reading, now)
        elif reading is not None:
            self._input('reading', now, reading[0], reading[1], reading[2], log={'why': 'reacquire'})
        else:
            self._input('reading', now, None, None, False, log={'why': 'reacquire'})
        if reading is None:
            # The first retry comes REACQUIRE_MS after the failure that asked for it; each one that fails doubles the
            # wait for the next.
            self._backoff_ms = min(REACQUIRE_MAX_MS, self._backoff_ms * 2)
            self._reacquire_at = now + self._backoff_ms
        else:
            self._reacquire_at = None
            self._backoff_ms = REACQUIRE_MS
        return reading

    # ---- inputs and actions ----

    def _input(self, name, now, *args, log=None, **kw):
        """Call one flow input and perform its actions. A failing input is logged; the thread goes on. key_up returns
        what the flow said before its actions were performed (None when it failed); the tap's answer is the flow's
        tap_said after them (see _key_up)."""
        before = self._digest()
        prior = (self.flow.windows_db, self.flow.windows_pct, self.flow.device_id)
        try:
            result = getattr(self.flow, name)(*args, now, **kw)
        except Exception as error:
            self._log('error', repr=repr(error)[:500], **{'in': name})
            return None
        said = None
        if name == 'key_up':
            result, said = result
        after = self._digest()
        if (name in ('reading', 'set_result') and after['windowsDb'] != before['windowsDb'] and after['lead']
                and not after['audible']):
            # Windows moved while the music is silent: the silence clamp (R7, the tick's) comes in this pump, not up
            # to TICK_MS later, so music that resumes right after a raise in silence never starts over the level.
            self._tick_at = min(self._tick_at, now)
        if result or after != before:
            line = {'in': name, 'args': [_jsonable(a) for a in args], 'out': [_summary(a) for a in result],
                    'state': after}
            if kw:
                line['kw'] = {k: _jsonable(v) for k, v in kw.items()}
            if log:
                line.update(log)
            if said is not None:
                line['said'] = said
            self._log('in', **line)
        self._perform(result, now, prior)
        return said

    def _perform(self, actions, now, prior=(None, None, None)):
        sets = 0
        for action in actions:
            if isinstance(action, (F.SetWindows, F.SetWindowsPct)):
                sets += 1
                if sets > 1:
                    self._log('error', where='perform', repr=f'a second Windows set in one list: {action!r}')
                    continue
                self._set(action, now)
            elif isinstance(action, F.Publish):
                self._publish()
            elif isinstance(action, F.Like):
                self._like(action, prior)
            elif isinstance(action, F.Log):
                self._log('flow', event=action.event, fields=_jsonable(action.fields))
            else:
                self._log('error', where='perform', repr=f'unknown action {action!r}')

    def _set(self, action, now):
        """Carry out one Windows set and give its result to the flow before anything else; after 'unknown', read
        Windows again at once by the device rule."""
        endpoint = self.endpoint
        started = time.monotonic()
        if endpoint is None:
            result = ('failed', 'no system volume')
        else:
            try:
                if isinstance(action, F.SetWindowsPct):
                    result = endpoint.set_pct(action.basis_db, action.target_pct)
                else:
                    result = endpoint.compare_and_set(action.basis_db, action.target_db)
            except Exception as error:      # the Endpoint returns results; a raise is a bug, logged and refused
                result = ('failed', repr(error)[:300])
        outcome = result[0]
        target = action.target_pct if isinstance(action, F.SetWindowsPct) else action.target_db
        fields = {'action': action.kind, 'target': _round(target), 'basis': _round(action.basis_db), 'outcome': outcome,
                  'ms': round((time.monotonic() - started) * 1000, 1)}
        if outcome in ('moved', 'changed'):
            fields.update(after_db=result[1], after_pct=result[2], muted=result[3])
        else:
            fields['error'] = result[1] if len(result) > 1 else None
        self._log('set', **fields)
        if outcome == 'moved' and action.kind == 'hold' and self._hold_steps is not None:
            self._hold_steps[1] += 1          # the flow sets Windows for a hold only while it is the current one
        if outcome == 'moved':
            self._input('set_result', now, action, 'moved', result[1], result[2])
        elif outcome == 'changed':
            self._input('set_result', now, action, 'changed', result[1], result[2], muted=result[3])
        elif outcome == 'unknown':
            self._input('set_result', now, action, 'unknown', None, None)
            self._readback_after_unknown(now)
        else:
            self._input('set_result', now, action, 'failed', None, None)
            if endpoint is not None and endpoint.needs_reacquire and self._reacquire_at is None:
                self._reacquire_at = now + self._backoff_ms

    def _readback_after_unknown(self, now):
        """The set went through and its read-back failed: reacquire and read at once, before any other input, and
        send that reading by the device rule. It is the set's read-back.

        The depth guard only protects against a future flow that asks for a Windows set inside a read-back: today the
        read-back gives the flow reading() or device(), and neither returns a set (sets come only from key_up, key_down
        and tick), so the depth never passes 1 and every read-back runs."""
        if self._readback_depth >= MAX_NESTED_READBACKS:
            self._log('error', where='readback', repr='too many unknown sets in a row; the next retry reads')
            if self._reacquire_at is None:
                self._reacquire_at = now + self._backoff_ms
            return
        self._readback_depth += 1
        try:
            self._reacquire(now, 'readback')
        finally:
            self._readback_depth -= 1

    def _publish(self):
        """The state for the page and the routes: the flow's, with flow times as wall times and the owner's fields."""
        state = self.flow.state()
        offset = self._wall() - self._clock()
        system = not self.portable
        drained = state['lastDrainAt']
        snap = {
            'volume': 'owner', 'lead': state['lead'], 'leadPid': self._lead_pid, 'lastLeadPid': self._last_lead_pid,
            'gainDb': state['gainDb'], 'levelDb': state['levelDb'], 'levels': state['levels'],
            'raiseTimes': [t + offset for t in state['raiseTimes']],
            'lastDrainAt': None if drained is None else drained + offset,
            'windowsDb': state['windowsDb'] if system else None,
            'windowsPct': state['windowsPct'] if system else None,
            'muted': state['muted'], 'deviceId': state['deviceId'] if system else None,
            'sounding': state['sounding'], 'audible': state['audible'], 'routed': state['routed'],
            'gesture': state['gesture'], 'pending': state['pending'], 'system': system,
        }
        with self._cond:
            self._token_n += 1
            snap['token'] = f'{self._boot}-{self._token_n}'
            self._snapshot = snap
            self._cond.notify_all()

    def _like(self, action, prior=(None, None, None)):
        """A Like from the flow becomes a volume_changes row, written on the recorder thread. prior: the flow's
        (windows_db, windows_pct, device_id) before the input that brought it."""
        moment = action.moment if isinstance(action.moment, dict) else None
        if not moment or not moment.get('videoId'):
            self._log('like_dropped', source=action.source, why='no moment', net_db=_round(action.net_db))
            return
        pct = self._like_pct(action, prior)
        pos = moment.get('pos')
        row = {'videoId': moment['videoId'], 'level': round(pct) if _finite(pct) and not self.portable else None,
               'direction': 'up', 'pos': round(pos, 3) if _finite(pos) and pos >= 0 else None,
               'queue_id': moment.get('queue_id'), 'source': action.source,
               'net_db': _round(action.net_db), 'windows_db': None if self.portable else _round(action.windows_db),
               'gain_db': _round(action.gain_db), 'heard_db': _round(action.heard_db)}
        self._log('like', **row)
        if self._recorder is None:
            self._recorder = threading.Thread(target=self._record_likes, name='volume-likes', daemon=True)
            self._recorder.start()
        self._likes.put(row)

    def _like_pct(self, action, prior):
        """The row's `level`: the Windows percent of the reading the Like's windows_db is, or None. A Like often comes
        in another input than the reading it counts (the fourth review of #285): a tap whose set the listener's hand
        overtook likes its gain part at the tap's own Windows, while the flow already holds the hand's; a gesture that
        device() settles likes the old device's Windows, while the flow already holds the new device's. So the percent
        is the flow's now when its dB is the Like's on the same device, else the one before that input, else unknown;
        never the percent of another reading."""
        flow = self.flow
        if not _finite(action.windows_db):
            return None
        current = (flow.windows_db, flow.windows_pct, flow.device_id)
        candidates = (current, prior) if current[2] == prior[2] else (prior,)   # after device(): the old device's
        for db, pct, _device in candidates:
            if _finite(db) and _finite(pct) and abs(db - action.windows_db) <= LIKE_PCT_DB:
                return pct
        return None

    def _record_likes(self):
        while True:
            row = self._likes.get()
            if row is None:
                return
            try:
                self._record(row)
            except Exception as error:
                self._log('error', where='like', repr=repr(error)[:500])

    # ---- the lead ----

    def _active(self):
        try:
            return self.bus.alive().get('active')
        except Exception as error:
            self._log('error', where='bus', repr=repr(error)[:300])
            return None

    def _on_report(self, report, now):
        pid, gen = report['pid'], report['gen']
        left = self._left.setdefault(pid, deque(maxlen=LEFT_GENS))
        if gen in left:
            # A late report of a generation that left or was replaced: never fed, never stored.
            self._log('report_dropped', pid=pid, gen=gen, leaving=report['leaving'])
            return
        stored = self._reports.get(pid)
        if report['leaving']:
            left.append(gen)
            if stored is None or stored[0]['gen'] == gen:
                self._reports[pid] = (report, now)
        else:
            if stored is not None and stored[0]['gen'] != gen and stored[0]['gen'] not in left:
                # A new generation of this page reported: the old one is gone for good (each run of the page code
                # draws a new id), so a late report from it must not take the lead back.
                left.append(stored[0]['gen'])
            self._reports[pid] = (report, now)
        self._evaluate_lead(now, fresh=report)

    def _leads(self, pid):
        stored = self._reports.get(pid) if pid else None
        if stored is None:
            return None
        report = stored[0]
        if report['protocol'] != PROTOCOL or report['leaving'] or report['gen'] in self._left.get(pid, ()):
            return None
        return stored

    def _evaluate_lead(self, now, fresh=None):
        """Lead or follow by the active page's latest report; adopt() and follow() only on a change of lead."""
        active = self._active()
        if self._retired:
            if self._lead_pid is not None:
                self._follow(now, 'retire', gen=None, keep='retire')
            return
        stored = self._leads(active)
        if stored is None:
            if self._lead_pid is not None:
                was, why = self._lead_pid, self._why_not(active)
                # The lead page said it is leaving while it stays the active page: its code swaps in place (M58).
                swap = active == was and why in ('leaving', 'generation left')
                if swap and self._wait_swap(now, was):
                    return
                self._follow(now, why, gen=None, keep='swap' if swap else None)
            return
        report, received = stored
        gen = report['gen']
        if self._lead_pid is None:
            self._enter(active, report, received, now, 'lead')
        elif self._lead_pid == active and self._lead_gen != gen:
            # The same page in a new generation whose leaving was late or lost: the old generation's lead ends first.
            self._follow(now, 'new generation', gen=gen, keep='swap')
            self._enter(active, report, received, now, 'new generation')
        elif self._lead_pid != active:
            # Another protocol-2 page became active: re-adopt while leading (the flow's levels win; the lower gain).
            self._enter(active, report, received, now, 'another page')
        elif fresh is report:
            self._feed(report, received, now)

    def _wait_swap(self, now, pid):
        """An in-place swap: the old generation said it leaves; the new one says hello at the end of its code, tens of
        ms later or more. The flow keeps leading meanwhile, for SWAP_PARK_MS at most, so a change of the listener's
        hand in that gap is a gesture of the music that plays (followed, it would be a new baseline, and the new
        generation's lead entry would take a raise off while the music sounds). The hello then follows and adopts in
        one step, as when it comes first. True while it waits."""
        if self._leaving_at is None:
            self._leaving_at = now
            self._log('lead', to='wait', pid=pid, why='leaving')
        return now - self._leaving_at < SWAP_PARK_MS

    def _older_code(self, now, why):
        """A request only a page from before the owner makes (GET or POST /api/volume, GET /api/volume-wait). While the
        lead waits for a swap's new generation, the new code is an older page, which runs its own flow and takes the
        taps itself: the owner follows at once, with no swap to wait for. Once it follows after a swap or a retire, an
        older page writes its own store (its level in ceilingDb, and no levels), which can be newer than the flow's
        levels: the next lead entry takes the page's store again."""
        if self._leaving_at is not None and self._lead_pid is not None:
            self._follow(now, f'older page ({why})', gen=None, keep=None)
        elif self._swap is not None and self._swap['levels'] is not None:
            self._swap['levels'] = None
            self._log('swap_levels_dropped', why=why)

    def _follow(self, now, why, gen, keep):
        """follow(); `keep` ('swap' or 'retire') records what the flow had for the page's next lead entry."""
        was = self._lead_pid
        self._leaving_at = None
        self._swap = self._swap_record(was, now, keep) if keep else None
        self._lead_pid = self._lead_gen = None
        self._log('lead', to='follow', pid=was, gen=gen, why=why)
        self._input('follow', now)

    def _swap_record(self, pid, now, kind):
        """Before follow() at an in-place swap ('swap') or a retire ('retire'): what the flow had, for the lead entry of
        the same page that comes next (its new generation, or the same one when the restart does not go ahead).
        - Its levels, raise times and drain time. The page's store is a copy of what the owner published, written one
          page latency after each Publish, and the old generation stops writing it when it leaves: a level the flow set
          just before (a gesture that settled by quiet, a first look) is not in it yet. Taken from the store, that
          level would be lost, the next tap would raise toward the older one, over the level the listener has just
          chosen. While the owner follows nobody else changes them (a page writes the store only from the owner's
          state), except a page from before the owner (see _older_code). A level follow() itself settles is kept by
          the flow (R3), from these levels as the store's view.
        - The gain the flow last published, while Windows is known. The new generation plays the gain the old one
          played, which lags the published one by the page's latency: a return step's make-up, or a tap's gain,
          published just before the swap would be lost for good, and the music would stay that much quieter. An up
          step still waiting for the page never moved Windows, so its lowered gain goes back, as at its deadline
          (R4)."""
        flow = self.flow
        gain = flow.gain_db
        if gain is not None and flow.windows_db is not None:
            pending = flow.pending
            if pending and pending.get('kind') == 'up' and pending.get('phase') == 'await_page':
                gain = min(F.GAIN_CEIL_DB, gain + pending['want'])
        else:
            gain = None
        return {'kind': kind, 'pid': pid, 'at': now, 'levels': dict(flow.levels), 'raise_times': list(flow.raise_times),
                'last_drain_at': flow.last_drain_at, 'gain': gain, 'windows_db': flow.windows_db,
                'device': flow.device_id}

    def _swapping(self, now):
        """Whether the active page left for a new generation of itself moments ago and the owner follows meanwhile."""
        swap = self._swap
        return (swap is not None and swap['kind'] == 'swap' and not self.flow.lead and now - swap['at'] < SWAP_PARK_MS
                and swap['pid'] == self._active())

    def _why_not(self, active):
        if active is None:
            return 'no active page'
        stored = self._reports.get(active)
        if stored is None:
            return 'no report'
        if stored[0]['leaving']:
            return 'leaving'
        if stored[0]['protocol'] != PROTOCOL:
            return f"protocol {stored[0]['protocol']}"
        return 'generation left'

    def _enter(self, pid, report, received, now, why):
        self._leaving_at = None
        self._lead_pid, self._lead_gen, self._last_lead_pid = pid, report['gen'], pid
        self._log('lead', to='lead', pid=pid, gen=report['gen'], why=why)
        # R7: the first lead entry of this flow may come under a page that played on while the worker restarted (an
        # update, a crash). restarted=True lets the flow keep heard as the page last played it, while Windows still
        # reads what the earlier owner published to the store on the same device, until the next silence: a restart is
        # never an audible drop (the second review of #285). Every later lead entry is this flow's own and says nothing.
        restarted, self._restarted = self._restarted, False
        self._input('adopt', now, self._adopt_report(report, pid, now), **({'restarted': True} if restarted else {}))
        self._swap = None
        self._feed(report, received, now)
        if self._parked:
            if self.flow.sounding and (not self._routed or self._browser_at is None or now >= self._browser_at):
                self._browser_check(now, force=True)    # as for a tap that comes now (see _on_cmd)
            if not self._park_reason(now):
                self._flush_parked(now)
            # Else they wait for where the music that has just started plays: _due answers them.

    def _feed(self, report, received, now):
        # A stored report older than the flow's staleness says nothing about now: it does not count as sounding.
        sounding = report['sounding'] and now - received < F.SOUNDING_STALE_MS
        moment = report['moment']
        if moment is not None and moment['playing'] and moment['pos'] is not None and now > received:
            # The flow counts a moment from when it gets it: a stored report's position moved on meanwhile.
            moment = dict(moment, pos=round(moment['pos'] + (now - received) / 1000, 3))
        self._input('page', now, sounding, moment, report['appliedGainDb'], self._routed)

    def _adopt_report(self, report, pid=None, now=None):
        """The report as adopt() takes it: the store's wall times as flow times. Three things the owner knows better
        than the page's report:
        - the store's ceilingDb is the level of the device the store names (deviceId); it fills the current device
          only when that is the same one, or when the store names none (an older page's). The flow fills a device it
          has no level for from ceilingDb (R9): the speakers' level would become the headphones' at their first lead
          entry, and taps would raise toward it.
        - at the lead entry of the page whose in-place swap or retire the owner recorded (see _swap_record), within
          SOUNDING_STALE_MS, the levels, raise times and drain time are the flow's own from before follow(): the page's
          store is an older copy of them.
        - there, with Windows where it was, the gain is the higher of the page's and the one the flow published before
          follow(); the lead entry's clamp still bounds it (R7).
        The store's windowsDb and deviceId go through as they are: they are what the owner last published, and the
        flow counts them only at a restart's lead entry (see _enter)."""
        applied = report['appliedGainDb']
        swap = self._swap
        same = swap is not None and swap['pid'] == pid and now is not None and now - swap['at'] < F.SOUNDING_STALE_MS
        if (same and swap['gain'] is not None and swap['device'] == self.flow.device_id
                and self.flow.windows_db is not None and abs(self.flow.windows_db - swap['windows_db']) <= F.EPS_DB):
            applied = swap['gain'] if applied is None else max(applied, swap['gain'])
        own = same and swap['levels'] is not None
        store = report.get('store')
        if store is None and not own:
            return {'appliedGainDb': applied, 'store': None}
        store = store or {}
        offset = self._wall() - self._clock()
        clean = {k: store[k] for k in ('gainDb', 'levels', 'windowsDb', 'deviceId') if k in store}
        if 'ceilingDb' in store and store.get('deviceId') in (None, self.flow.device_id):
            clean['ceilingDb'] = store['ceilingDb']
        if 'raiseTimes' in store:
            clean['raiseTimes'] = [int(t - offset) for t in store['raiseTimes']]
        if 'lastDrainAt' in store:
            clean['lastDrainAt'] = int(store['lastDrainAt'] - offset)
        if own:
            clean.update(levels=dict(swap['levels']), raiseTimes=list(swap['raise_times']),
                         lastDrainAt=swap['last_drain_at'])
        return {'appliedGainDb': applied, 'store': clean}

    # ---- commands ----

    def _on_cmd(self, parsed, now, box=None):
        """A volume command -> (HTTP status, answer), or None when a tap waits for an in-place swap (_flush_parked
        answers it)."""
        cmd = parsed['cmd']
        if cmd == 'volup':
            if self._hold_id is not None:
                # A tap right after a hold can overtake that hold's volcancel: the tap ends the hold.
                hold = self._hold_id
                self._input('key_cancel', now, hold)
                self._end_hold(hold)
            if self.flow.lead:
                if self.flow.sounding and (not self._routed or self._browser_at is None or now >= self._browser_at):
                    # Where the music plays decides the tap's Windows part (R5): asked now, not taken from an answer
                    # that is due or that said elsewhere.
                    self._browser_check(now, force=True)
                    if box is not None and not self._routed and self._starting(now):
                        # The music has just started: the browser's audio session may not be active yet. The tap waits
                        # for the next answer, within ROUTED_GRACE_MS of the start, rather than lose its Windows part.
                        self._parked.append(box)
                        self._log('cmd_parked', cmd=cmd, why='routed')
                        return None
                return self._key_up(now)
            if box is not None and self._swapping(now):
                # The lead page is swapping its code in place: the old generation left, the new one has not reported.
                # Forwarded, the tap would reach the new generation, which leaves taps to the owner, and be lost.
                self._parked.append(box)
                self._log('cmd_parked', cmd=cmd, why='swap')
                return None
            return self._forward_volup()
        hold = parsed['hold']
        if cmd == 'voldown':
            if hold in self._ended:
                return 200, {'ok': True, 'volume': 'owner', 'said': 'ended'}
            if hold == self._keys_lower or (self.endpoint is None and not self.portable):
                # No Endpoint (it failed to build): the owner cannot set Windows, and would answer for a hold that
                # lowers nothing. An answer without "volume": "owner" makes the keys lower Windows themselves for this
                # hold, to its end, so there is still one writer even if the Endpoint comes back meanwhile.
                if self._hold_id is not None and self._hold_id != hold:
                    self._end_hold(self._hold_id)
                self._keys_lower = hold
                return 200, {'ok': True, 'said': 'no_system_volume'}
            if self._hold_id is not None and self._hold_id != hold:
                self._end_hold(self._hold_id)
            if self._hold_id != hold:
                self._hold_steps = [hold, 0]
            self._hold_id = hold
            self._input('key_down', now, hold)
            return 200, {'ok': True, 'volume': 'owner', 'said': 'lowering'}
        if hold == self._keys_lower:
            self._end_hold(hold)
            return 200, {'ok': True}
        self._input('key_cancel', now, hold)
        self._end_hold(hold)
        answer = {'ok': True, 'volume': 'owner'}
        if self._hold_steps is not None and self._hold_steps[0] == hold:
            # How far the hold took Windows down, for the keys' log line (#340); also after a tap overtook it.
            answer['steps'] = self._hold_steps[1]
        return 200, answer

    def _key_up(self, now):
        """A tap the flow takes (R5), answered with what it turned out to do: _input has performed key_up's actions by
        then (the Windows set, its set_result and, after 'unknown', the read-back), and the flow's tap_said says
        'no_room' when nothing it could see rose: the Windows part did not land, or was never seen to land, and the gain
        took nothing. A set nobody saw land (its read-back failed too) may still have raised Windows by about the part it
        asked, or by up to one rounding of the endpoint more; whatever that puts over the level comes off at the next
        known reading's clamp (R7), and none of it is liked. While Windows is unknown here (no Endpoint, or a failed
        read or unseen set the reacquire has not mended yet) and the page sounds, the flow says 'windows_unknown',
        which the keys show with no label, unless Windows was last known muted: a failed read keeps the last mute state
        known, so a tap after a mute whose unmute was not read still says 'silent' until a reading comes."""
        if self._input('key_up', now) is None:
            return 500, {'error': 'volume owner failed', 'volume': 'owner'}
        return 200, {'ok': True, 'volume': 'owner', 'said': self.flow.tap_said}

    def _forward_volup(self):
        if self.bus.send('volup'):
            return 200, {'ok': True, 'volume': 'owner', 'said': 'forward'}
        return 409, {'error': 'no player page open', 'volume': 'owner'}

    def _give_cmd(self, box, parsed, result):
        status, answer = result
        self._log('cmd', cmd=parsed['cmd'], hold=parsed.get('hold'), n=parsed.get('n'), said=answer.get('said'),
                  status=status)
        box.give((status, answer))

    def _park_reason(self, now):
        """Whether parked taps still wait: for an in-place swap's new generation, or for where the music that has just
        started plays."""
        return self._swapping(now) or (self.flow.lead and not self._routed and self._starting(now))

    def _flush_parked(self, now):
        """Answer the taps that waited: the flow's tap once the owner leads (the new generation of a swap reported, or
        the music's routed is known or its grace is over), else (no new generation within SWAP_PARK_MS) forwarded as
        before."""
        parked, self._parked = self._parked, []
        for box in parked:
            if box.abandoned or box.done.is_set():
                continue
            self._give_cmd(box, {'cmd': 'volup'}, self._key_up(now) if self.flow.lead else self._forward_volup())

    def _end_hold(self, hold):
        """A hold id that was cancelled, overtaken by a tap or replaced: its later voldowns are ignored. Ids are
        compared for equality only: the keys take them from the wall clock, which can go back."""
        if hold not in self._ended:
            self._ended.append(hold)
        if self._hold_id == hold:
            self._hold_id = None
        if self._keys_lower == hold:
            self._keys_lower = None

    def _no_endpoint(self):
        """No Endpoint on Windows (it failed to build): the owner cannot read or set through it, but the old functions
        of the desktop module need no callbacks and may still work. Called on this thread only, they keep one writer."""
        return self.endpoint is None and not self.portable and self.legacy is not None

    def _route_read(self, now):
        """GET /api/volume: {"volume", "db"} read now, through the Endpoint or, without one, the old functions."""
        if self._no_endpoint():
            return self._legacy_read()
        reading = self._read(now, 'route')
        return None if reading is None else {'volume': round(reading[1]), 'db': reading[0]}

    def _legacy_read(self):
        try:
            pct, db = self.legacy.system_volume(), self.legacy.system_volume_db()
        except Exception as error:
            self._log('error', where='legacy_read', repr=repr(error)[:300])
            return None
        if not _finite(pct) or not _finite(db):
            return None
        return {'volume': round(pct), 'db': db}

    def _on_legacy_set(self, parsed, now):
        """An older page's POST /api/volume while the owner follows: the old setter on this thread, then a read."""
        no_endpoint = self._no_endpoint()
        if self.flow.lead or (self.endpoint is None and not no_endpoint) or self.legacy is None or not parsed:
            return self._windows_answer(self._snapshot), False
        try:
            if 'db' in parsed:
                self.legacy.set_system_volume_db(parsed['db'])
            elif 'level' in parsed:
                self.legacy.set_system_volume(parsed['level'])
        except Exception as error:
            self._log('error', where='legacy_set', repr=repr(error)[:300])
        self._log('legacy_set', endpoint=not no_endpoint, **{k: _jsonable(v) for k, v in parsed.items()})
        if no_endpoint:
            answer = self._legacy_read()
            return (answer if answer is not None else self._windows_answer(self._snapshot)), True
        reading = self._read(now, 'legacy_set')
        if reading is None:
            return self._windows_answer(self._snapshot), True
        return {'volume': round(reading[1]), 'db': reading[0]}, True

    # ---- the diagnosis log ----

    def _digest(self):
        state = self.flow.state()
        return {k: _round(state[k]) for k in ('lead', 'gainDb', 'levelDb', 'windowsDb', 'windowsPct', 'sounding',
                                              'audible', 'routed', 'gesture', 'pending')}

    def _log(self, kind, **fields):
        line = {'t': self._wall(), 'm': self._clock(), 'kind': kind}
        line.update(fields)
        try:
            text = json.dumps(line, default=repr, allow_nan=False) + '\n'
        except (TypeError, ValueError):
            text = json.dumps({'t': line['t'], 'm': line['m'], 'kind': kind, 'repr': repr(fields)[:1000]}) + '\n'
        with self._log_lock:
            try:
                path = self.log_path
                mode = 'a'
                try:
                    size = path.stat().st_size
                    if size + len(text) > self.log_max_bytes:
                        try:
                            os.replace(path, path.with_name(path.name + '.1'))
                        except OSError:
                            # On Windows a reader that holds either file (Get-Content -Wait while diagnosing) stops
                            # the move. The line still goes in, and the next line tries again; past twice the cap the
                            # file starts over in place, so the disk stays bounded.
                            if size + len(text) > 2 * self.log_max_bytes:
                                mode = 'w'
                except FileNotFoundError:
                    path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, mode, encoding='utf-8') as out:
                    out.write(text)
            except OSError:
                pass


def _jsonable(value):
    """A value for the log: floats rounded, actions and other objects as short text."""
    if isinstance(value, float):
        return _round(value) if math.isfinite(value) else None
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == 'raiseTimes' and isinstance(item, list):
                out[key] = len(item)
            else:
                out[str(key)] = _jsonable(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return _summary(value)


def _summary(action):
    """One action in a few characters: set:step_up -10.3->-9.8, publish, like:key 2.1dB, log:drain."""
    if isinstance(action, F.SetWindows):
        return f'set:{action.kind} {action.basis_db:.3f}->{action.target_db:.3f}'
    if isinstance(action, F.SetWindowsPct):
        return f'set:{action.kind} {action.basis_db:.3f}->{action.target_pct:.1f}%'
    if isinstance(action, F.Publish):
        return 'publish'
    if isinstance(action, F.Like):
        video = action.moment.get('videoId') if isinstance(action.moment, dict) else None
        return f'like:{action.source} {action.net_db:.2f}dB {video}'
    if isinstance(action, F.Log):
        return f'log:{action.event}'
    return repr(action)[:200]


def _default_factory():
    if sys.platform != 'win32':
        return None

    def build(events):
        from desktop.windows.volume import Endpoint
        return Endpoint(events)
    return build


_DEFAULT = object()


def start(root, *, endpoint_factory=_DEFAULT, bus=None, record=None, legacy=None, **kw) -> Owner:
    """Build and start the worker's owner; running() returns it until stop(). Windows gets the Endpoint, any other
    system the portable owner. The defaults are imported here, at run time, never at this module's load."""
    global _running
    if endpoint_factory is _DEFAULT:
        endpoint_factory = _default_factory()
    if bus is None:
        import page_bus as bus
    if record is None:
        import volume_events
        record = volume_events.record_like
    if legacy is None:
        import desktop as legacy
    owner = Owner(root, endpoint_factory=endpoint_factory, bus=bus, record=record, legacy=legacy, **kw)
    owner.start()
    _running = owner
    return owner
