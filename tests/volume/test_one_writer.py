"""ADR-0009: one owner of the Windows volume. Only the volume owner's thread and the fallbacks for when no owner runs
may call a Windows volume setter; any other module that sets Windows would be a second writer again (#180, #280)."""

import re
import subprocess
import unittest

from tests.paths import ROOT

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
    'desktop/windows/hotkeys/keys.py': "the keys' own lowering during a hold until #286, then the fallback when no "
                                       "owner answers",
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


if __name__ == '__main__':
    unittest.main()
