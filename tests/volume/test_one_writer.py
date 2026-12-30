"""ADR-0009: one owner of the Windows volume. Only the volume owner's thread and the fallbacks for when no owner runs
may call a Windows volume setter; any other module that sets Windows would be a second writer again (#180, #280). The
page plays the gain the owner publishes and keeps no copy of the rules (#285)."""

import re
import subprocess
import unittest

from tests.paths import ROOT
from volume import flow, owner

SETTERS = re.compile(r'\b(set_system_volume|set_system_volume_db|SetMasterVolumeLevel|SetMasterVolumeLevelScalar|'
                     r'SetMute|compare_and_set|set_pct)\b')

# Each file that may name a setter, and why.
ALLOWED = {
    'desktop/windows/volume.py': 'the Endpoint and the old functions themselves',
    'desktop/windows/__init__.py': 're-exports the old functions',
    'desktop/__init__.py': 're-exports the old functions',
    'desktop/portable.py': 'the same names off Windows, setting nothing',
    'volume/owner.py': 'the owner thread, the one writer while the worker runs',
    'volume_events.py': 'the old POST /api/volume while no owner runs',
    'desktop/windows/hotkeys/keys.py': "the keys' fallback for a hold that no owner takes (an older worker, no "
                                       "worker, an owner without the Windows volume)",
}


class OneWriter(unittest.TestCase):
    def test_only_the_owner_and_the_fallbacks_call_a_windows_setter(self):
        listed = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '*.py'],
                                cwd=ROOT, capture_output=True, check=True).stdout
        found = set()
        for name in listed.decode('utf-8').split('\0'):
            if not name or name.startswith('tests/'):
                continue
            if SETTERS.search((ROOT / name).read_text(encoding='utf-8', errors='replace')):
                found.add(name)
        self.assertEqual(sorted(found - set(ALLOWED)), [], 'a second writer of the Windows volume (ADR-0009)')
        self.assertIn('volume/owner.py', found)

    def test_the_keys_lower_windows_only_where_no_owner_takes_the_hold(self):
        # keys.Keys calls set_volume only in _lower, for a hold marked `here` (lowers_here: the answer lacked
        # "volume": "owner", or no worker listens), and the keys press no Windows Volume key (#278, #286).
        source = (ROOT / 'desktop/windows/hotkeys/keys.py').read_text(encoding='utf-8')
        calls = [line.strip() for line in source.splitlines() if 'self.set_volume(' in line]
        self.assertEqual(calls, ['self.set_volume(max(0, vol - LOWER_STEP))'])
        lower = source.split('    def _lower(self, now):', 1)[1].split('\n    def ', 1)[0]
        self.assertIn('if lowering["here"]:', lower)
        self.assertLess(lower.index('if lowering["here"]:'), lower.index('self.set_volume('))
        for press in ('keybd_event', 'SendInput', 'VK_VOLUME', '0xAE', '0xAF'):
            self.assertNotIn(press, source)


class ThePage(unittest.TestCase):
    """player.html after the switch (#285): it reads the owner's state, reports what it plays, and sets nothing."""

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / 'player.html').read_text(encoding='utf-8')

    def test_the_page_never_posts_a_windows_volume(self):
        # GET /api/volume (an older worker's scale) takes no body; a POST there would set Windows past the owner.
        self.assertEqual(re.findall(r"""['"]/api/volume['"]\s*,""", self.html), [], 'the page sets the Windows volume')
        self.assertNotIn('/api/volume-wait', self.html, 'the page waits on Windows itself instead of the owner state')

    def test_the_page_constants_are_the_flows(self):
        def const(name):
            found = re.search(r'\b' + name + r'\s*=\s*(-?[0-9.]+)', self.html)
            self.assertIsNotNone(found, name + ' is gone from player.html')
            return float(found.group(1))
        self.assertEqual(const('WINDOWS_HOME'), flow.WINDOWS_HOME)
        self.assertEqual(const('GAIN_FLOOR_DB'), flow.GAIN_FLOOR_DB)
        self.assertEqual(const('AT_LEVEL_DB'), flow.AT_LEVEL_DB)
        self.assertEqual(const('VOLUME_PROTOCOL'), owner.PROTOCOL)
        self.assertRegex(self.html, r"VOLUME_STORE\s*=\s*'adhd-player\.volume-flow'",
                         'the store key is read by the next run and by an older page')

    def test_the_page_keeps_no_copy_of_the_rules(self):
        names = ('DRAIN_DB', 'SETTLE_MS', 'MOVE_STEP_DB', 'RAISE_WINDOW_MS', 'moveStep', 'drainTick', 'handSettled')
        for name in names:
            self.assertNotRegex(self.html, r'\b' + name + r'\b', name + ': the rules live in volume/flow.py (ADR-0009)')


if __name__ == '__main__':
    unittest.main()
