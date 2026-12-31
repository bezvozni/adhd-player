"""Fakes for the volume owner's tests (volume/owner.py): an Endpoint, page_bus, a clock and the like recorder.

Not a test file itself (its name does not start with test_), so tests/test_owner.py and tests/desktop's route tests
share it.
"""

import json
import math
import tempfile
import threading
from pathlib import Path

from volume import owner as O

T0 = 1_000_000                       # the flow's monotonic ms at the start
WALL0 = 1_767_000_000_000            # the wall ms (Date.now()) at the start
MOMENT = {'videoId': 'track-a', 'queue_id': 7, 'pos': 12.5, 'at': WALL0, 'playing': True}


def db_of(pct):
    """The fake endpoint's taper (the one of tests/volume/test_flow.py): 100% is 0 dB, 50% about -10.33 dB."""
    return round(34.32 * math.log10(pct / 100), 3) if pct > 0 else -96.0


def pct_of(db):
    return round(max(0.0, min(100.0, 100 * 10 ** (db / 34.32))), 3)


class FakeEndpoint:
    """desktop.windows.volume.Endpoint's contract, scripted. It is bound to the thread that created it, like the real
    one, and writes every call to `calls`.

    reads, sets, reacquires, browser: the next results of read(), compare_and_set()/set_pct(), reacquire() and
    browser_session_active(); None in reads or reacquires is a failure (needs_reacquire). A set entry may be a
    callable (endpoint, basis, target) -> result. Without a script each call does what Windows would: read the current
    values, compare-and-set them, open the current default device."""

    def __init__(self, events, *, device='spk', db=None, pct=50.0, muted=False, inc=0.0, browser=True):
        self.events = events
        self.thread = threading.get_ident()
        self.default = device            # the default output device now
        self.opened = device             # the device this Endpoint has open (device_id())
        self.pct = pct
        self.db = db_of(pct) if db is None else db
        self.muted = muted
        self.inc_db = inc
        self.top_db = 0.0                # the range top of a usual endpoint
        self.needs_reacquire = False
        self.last_error = None
        self.reads, self.sets, self.reacquires, self.browser = [], [], [], []
        self.browser_default = browser
        self.calls = []
        self.closed = False

    def _call(self, name, *args):
        if threading.get_ident() != self.thread:
            raise RuntimeError('an Endpoint is used only on the thread that created it')
        self.calls.append((name,) + args)

    def names(self):
        return [call[0] for call in self.calls]

    def now(self):
        return (self.db, self.pct, self.muted)

    def move(self, pct=None, db=None):
        """Somebody else moved Windows (the listener, another program)."""
        if db is None:
            db = db_of(pct)
        self.db, self.pct = db, pct_of(db) if pct is None else pct

    def read(self):
        self._call('read')
        if self.reads:
            result = self.reads.pop(0)
            if result is None:
                self.needs_reacquire, self.last_error = True, 'reading the volume failed: scripted'
            return result
        return None if self.opened is None else self.now()

    def _set(self, name, basis, target, to_db):
        self._call(name, basis, target)
        if self.sets:
            result = self.sets.pop(0)
            return result(self, basis, target) if callable(result) else result
        if self.opened is None:
            return 'failed', 'no output device'
        if abs(self.db - basis) > 0.01:
            return ('changed',) + self.now()
        self.move(db=to_db(target))
        return ('moved',) + self.now()

    def compare_and_set(self, basis_db, target_db):
        return self._set('compare_and_set', basis_db, target_db, lambda target: round(target, 3))

    def set_pct(self, basis_db, target_pct):
        return self._set('set_pct', basis_db, target_pct, db_of)

    def reacquire(self):
        self._call('reacquire')
        self.needs_reacquire, self.last_error = False, None
        self.opened = self.default
        if self.reacquires:
            result = self.reacquires.pop(0)
            if result is None:
                self.needs_reacquire, self.last_error = True, 'opening the output device failed: scripted'
            return result
        return None if self.opened is None else self.now()

    def device_id(self):
        self._call('device_id')
        return self.opened

    def browser_session_active(self):
        self._call('browser')
        return self.browser.pop(0) if self.browser else self.browser_default

    def close(self):
        self._call('close')
        self.closed = True

    # ---- Windows calling the callbacks (from any thread) ----

    def push_volume(self, own=False, scalar=None, muted=None):
        self.events.put(('volume', own, self.pct / 100 if scalar is None else scalar,
                         self.muted if muted is None else muted))

    def push_device(self, device_id):
        self.default = device_id
        self.events.put(('device', 'eRender', 'eMultimedia', device_id))


class FakeBus:
    """page_bus: the active page and the commands sent to it."""

    def __init__(self, active='p1'):
        self.active = active
        self.sent = []

    def alive(self):
        return {'pages': 1 if self.active else 0, 'active': self.active}

    def send(self, command):
        if not self.active:
            return False
        self.sent.append(command)
        return True


class Clock:
    """The flow's monotonic ms; wall() is Date.now() on the same tick."""

    def __init__(self, now=T0, wall=WALL0):
        self.now, self.offset = now, wall - now

    def __call__(self):
        return self.now

    def wall(self):
        return self.now + self.offset

    def advance(self, ms):
        self.now += ms
        return self.now


class Recorder:
    """volume_events.record_like: the rows, and the thread each was written on."""

    def __init__(self):
        self.rows, self.threads = [], []
        self.cond = threading.Condition()

    def __call__(self, row):
        with self.cond:
            self.rows.append(row)
            self.threads.append(threading.current_thread().name)
            self.cond.notify_all()

    def wait(self, n, timeout=2.0):
        with self.cond:
            self.cond.wait_for(lambda: len(self.rows) >= n, timeout)
            return list(self.rows)


class FakeLegacy:
    """The desktop module's old setters, for an older page's POST /api/volume while the owner follows."""

    def __init__(self, endpoint_of):
        self.endpoint_of = endpoint_of
        self.calls = []

    def set_system_volume_db(self, db):
        self.calls.append(('db', db, threading.current_thread().name))
        self.endpoint_of().move(db=db)

    def set_system_volume(self, level):
        self.calls.append(('level', level, threading.current_thread().name))
        self.endpoint_of().move(pct=float(level))


INPUTS = ('adopt', 'follow', 'reading', 'device', 'page', 'set_result', 'key_up', 'key_down', 'key_cancel', 'tick')


class FlowSpy:
    """The owner's flow, with every input it gets written to `calls` as (name, args, kwargs)."""

    def __init__(self, flow, calls, fail=None):
        self.__dict__['_flow'], self.__dict__['_calls'], self.__dict__['_fail'] = flow, calls, fail or {}

    def __getattr__(self, name):
        attr = getattr(self._flow, name)
        if name not in INPUTS:
            return attr

        def call(*args, **kwargs):
            self._calls.append((name, args, kwargs))
            failing = self._fail.get(name)
            if failing:
                self._fail[name] -= 1
                raise RuntimeError(f'{name} failed (scripted)')
            return attr(*args, **kwargs)
        return call


def report(pid='p1', gen='g1', sounding=True, applied=-6.0, moment='default', store=None, protocol=2, leaving=False):
    """A page report as the route parses it."""
    body = {'pid': pid, 'gen': gen, 'protocol': protocol, 'sounding': sounding, 'appliedGainDb': applied,
            'moment': dict(MOMENT) if moment == 'default' else moment, 'store': store}
    if leaving:
        body['leaving'] = True
    return O.parse_report(body)


class Rig:
    """An Owner on fakes with no thread: the test drives it with pump() and a fake clock."""

    def __init__(self, test, *, portable=False, active='p1', factory=None, open_endpoint=True, **endpoint_kw):
        self.test = test
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.clock = Clock()
        self.bus = FakeBus(active)
        self.recorder = Recorder()
        self.ep = None
        self.legacy = FakeLegacy(lambda: self.ep)

        def build(events):
            self.ep = FakeEndpoint(events, **endpoint_kw)
            return self.ep
        self.owner = O.Owner(self.root, endpoint_factory=None if portable else (factory or build), bus=self.bus,
                             record=self.recorder, legacy=self.legacy, clock=self.clock, wall=self.clock.wall)
        test.addCleanup(self.owner.stop)
        self.calls = []
        self.owner.flow = FlowSpy(self.owner.flow, self.calls)
        if open_endpoint:
            self.owner._open_endpoint(self.clock())

    @property
    def flow(self):
        return self.owner.flow._flow

    def pump(self, ms=0):
        self.clock.advance(ms)
        self.owner.pump(self.clock())

    def run_for(self, ms, step=50):
        """Pump every `step` ms for `ms` ms."""
        for _ in range(ms // step):
            self.pump(step)

    def send_report(self, **kw):
        self.owner.page_report(report(**kw))

    def command(self, body, pump=True):
        box = O._Box(self.clock())
        self.owner.events.put(('cmd', O.parse_command(body), box))
        if pump:
            self.pump()
        return box

    def answer(self, body):
        return self.command(body).answer

    def lead(self, applied=0.0, level=-2.0, sounding=True, moment='default', **kw):
        """The active page p1 reports protocol 2 and the owner leads it."""
        store = kw.pop('store', {'levels': {'spk': level}} if level is not None else None)
        self.send_report(applied=applied, sounding=sounding, moment=moment, store=store, **kw)
        self.pump()
        self.test.assertTrue(self.flow.lead)

    def mark(self):
        self._mark, self._ep_mark = len(self.calls), len(self.ep.calls) if self.ep else 0

    def since(self):
        return self.calls[self._mark:]

    def names(self, calls=None):
        return [call[0] for call in (self.since() if calls is None else calls)]

    def ep_since(self):
        return self.ep.calls[self._ep_mark:]

    def log(self, kind=None):
        try:
            lines = self.owner.log_path.read_text(encoding='utf-8').splitlines()
        except FileNotFoundError:
            return []
        rows = [json.loads(line) for line in lines]
        return [row for row in rows if kind is None or row['kind'] == kind]
