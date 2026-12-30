"""The volume owner (volume/owner.py) on the real Endpoint of desktop/windows/volume.py, over the fake Windows of
tests/desktop/test_windows_volume.py: the owner's thread builds and uses the Endpoint, its own sets come back as its
own, a change by somebody else becomes the listener's gesture, and a device switch reaches the flow.

The owner runs its real thread; its clock is a fake that the test moves on, so the 4 s settle takes no 4 s."""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop.windows import volume
from tests.desktop.test_windows_volume import FakeWindows, notify, pct
from tests.volume.owner_fakes import WALL0, FakeBus, Recorder, report
from volume import flow as F
from volume import owner as O


class MovingClock:
    """A monotonic ms clock the test moves on; read from the owner's thread."""

    def __init__(self, now=1_000_000):
        self.now = now
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.now

    def wall(self):
        return self() - 1_000_000 + WALL0

    def advance(self, ms):
        with self.lock:
            self.now += ms


class OwnerOnEndpoint(unittest.TestCase):
    def setUp(self):
        self.windows = FakeWindows()
        self.windows.names = {10: 'msedgewebview2.exe'}                 # the exe's page, playing on the speakers
        self.speakers = self.windows.add('speakers', db=-32.625, sessions=[(10, 1)])   # 50% on the fake's scale
        modules = patch.dict(sys.modules, self.windows.modules())
        modules.start()
        self.addCleanup(modules.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = MovingClock()
        self.owner = O.Owner(Path(folder.name), endpoint_factory=volume.Endpoint, bus=FakeBus('p1'), record=Recorder(),
                             legacy=None, clock=self.clock, wall=self.clock.wall)
        self.owner.start()
        self.addCleanup(self.owner.stop)
        self.until(lambda: self.owner.snapshot()['windowsPct'] is not None, 'the owner never read Windows')

    def until(self, check, message, ms=2_000, step=250):
        """Move the owner's clock on in steps until `check()` holds. The owner's thread waits at most one tick (250 ms
        of real time) for its queue, so each step gives it time to run its timed duties once."""
        for _ in range(ms // step):
            if check():
                return
            self.clock.advance(step)
            time.sleep(0.3)
        self.assertTrue(check(), message)

    def lead(self, level):
        self.owner.page_report(report(applied=0.0, store={'levels': {'speakers': level}}))
        self.until(lambda: self.owner.snapshot()['lead'] and self.owner.snapshot()['sounding'], 'no lead')

    def errors(self):
        try:
            text = self.owner.log_path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return []
        return [line for line in text.splitlines() if '"kind": "error"' in line]

    def test_the_endpoint_is_built_and_used_on_the_owner_thread(self):
        owner_thread = self.owner._thread.ident
        self.assertEqual(self.windows.coinit, [(0, owner_thread)])       # COINIT_MULTITHREADED, on that thread
        self.assertEqual(self.owner.snapshot()['windowsPct'], pct(-32.625))
        self.assertEqual(self.owner.fresh_read(), {'volume': 50, 'db': -32.625})
        self.assertEqual(self.errors(), [], 'an Endpoint call came from another thread')

    def test_a_tap_sets_windows_with_the_owners_event_id(self):
        self.lead(level=-2.0)
        status, answer = self.owner.command({'cmd': 'volup'})
        self.assertEqual((status, answer['said']), (200, 'raised'))
        method, value, guid = self.speakers.volume.sets[-1]
        self.assertEqual(method, 'SetMasterVolumeLevel')
        self.assertTrue(guid.startswith(self.owner.endpoint.guid_prefix), 'the set carries no own event id')
        self.assertGreater(value, -32.625)
        # Windows tells about the owner's own change: a read, and no gesture. (Counted before the event: the owner's
        # thread may read before this thread counts.)
        reads = len([c for c in self.windows.calls if c[1] == 'GetMasterVolumeLevel'])
        notify(self.speakers.volume.callbacks[-1], pct(value) / 100, False, guid)
        self.until(lambda: len([c for c in self.windows.calls if c[1] == 'GetMasterVolumeLevel']) > reads, 'no read')
        self.assertFalse(self.owner.snapshot()['gesture'])
        self.assertEqual(self.errors(), [])

    def test_a_foreign_change_becomes_a_gesture_and_settles(self):
        self.lead(level=-36.0)                          # heard -32.6 is above: the clamp lowers the gain first
        level = self.owner.snapshot()['levelDb']
        self.assertEqual(level, -36.0)
        heard_before = self.owner.snapshot()['windowsDb'] + self.owner.snapshot()['gainDb']
        self.speakers.volume.db = -26.0                 # the listener raises Windows with the flyout
        notify(self.speakers.volume.callbacks[-1], pct(-26.0) / 100, False, None)
        self.until(lambda: self.owner.snapshot()['gesture'], 'the change did not open a gesture')
        self.until(lambda: not self.owner.snapshot()['gesture'], 'the gesture did not settle', ms=F.SETTLE_MS + 2_000,
                   step=1_000)
        state = self.owner.snapshot()
        heard_after = state['windowsDb'] + state['gainDb']     # a return step may have moved Windows meanwhile
        self.assertGreater(self.owner.snapshot()['levelDb'], level, 'a raise by hand did not raise the level')
        self.assertAlmostEqual(self.owner.snapshot()['levelDb'], heard_before + 6.625, delta=0.2)
        self.assertLessEqual(heard_after, self.owner.snapshot()['levelDb'] + 0.01)

    def test_a_device_switch_reaches_device_with_its_increment(self):
        self.windows.add('hdmi', db=-20.0, inc=0.5)
        self.windows.default = 'hdmi'
        for client in list(self.windows.clients):
            client.OnDefaultDeviceChanged(0, 1, 'hdmi')
        self.until(lambda: self.owner.snapshot()['deviceId'] == 'hdmi', 'the switch did not reach the flow',
                   ms=O.DEVICE_QUIET_MS + 1_000)
        self.assertEqual(self.owner.snapshot()['windowsDb'], -20.0)
        self.assertEqual(self.owner.flow.inc_db, 0.5)
        self.assertEqual(self.errors(), [])


if __name__ == '__main__':
    unittest.main()
