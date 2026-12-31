"""Until the switch (step 19 of #330) updates.py decides and updater/rules.py only states the rules (ADR-0011, #412).

So the two must not drift: a moment or a class changed in one place and not the other fails here, and nothing in the
player imports `updater` yet.
"""

import re
import subprocess
import unittest

import page_bus
import updates
from tests.paths import ROOT
from updater import rules


class SameRules(unittest.TestCase):
    def test_the_same_limits(self):
        for name in ("LOOK", "SLEPT", "QUIET_FOR", "KEY_QUIET", "POLL_FRESH", "BOOT_GRACE", "BOOT_WINDOW", "KEEP",
                     "NONE_FOLDERS", "NONE_FILES", "PAGE_FOLDERS"):
            self.assertEqual(getattr(updates, name), getattr(rules, name), name)
        # updates.quiet() asks page_bus.playing(), whose window is PLAYED_FOR: the rules' QUIET_FOR for sound
        self.assertEqual(page_bus.PLAYED_FOR, rules.QUIET_FOR)

    def test_the_same_classes(self):
        # updates.py knows three classes; a live-host change is a page change to it, and the runtime lock worker code.
        older = {"none": "none", "page": "page", "host": "page", "packages": "worker", "worker": "worker"}
        paths = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
        paths += ["something/new.bin", "uix/a.js", "player.htm", "desktop/windows/runtime-lock.json"]
        for path in paths:
            for host in (False, True):
                self.assertEqual(updates.classify(path), older[rules.classify(path, host)], path)


class NothingImportsTheModuleYet(unittest.TestCase):
    def test_no_production_file_imports_updater(self):
        files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True,
                               check=True).stdout.split()
        pattern = re.compile(r"^\s*(import updater|from updater[ .])", re.M)
        for name in files:
            if name.startswith(("tests/", "updater/")):
                continue
            text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
            self.assertIsNone(pattern.search(text), f"{name} imports updater before the switch (step 19 of #330)")


if __name__ == "__main__":
    unittest.main()
