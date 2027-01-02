"""Until the switch (step 19 of #330) updates.py decides and updater/rules.py only states the rules (ADR-0011, #412).

So the two must not drift: a moment or a class changed in one place and not the other fails here, and nothing in the
player imports `updater` yet but music.py's recovery of a half-done swap at a worker start (step 13, #435), which does
nothing until a swap runs, and the restart helper's transaction (step 14, #581), which runs only in a helper started
with a stage, and nothing starts one before the switch.
"""

import re
import subprocess
import unittest

import page_bus
import updates
from tests.paths import ROOT
from updater import boot, rules


class SameRules(unittest.TestCase):
    def test_the_same_limits(self):
        for name in ("LOOK", "SLEPT", "QUIET_FOR", "KEY_QUIET", "POLL_FRESH", "BOOT_GRACE", "BOOT_WINDOW", "KEEP",
                     "NONE_FOLDERS", "NONE_FILES", "PAGE_FOLDERS", "PAUSE_FOR", "START_PAUSED_WITHIN"):
            self.assertEqual(getattr(updates, name), getattr(rules, name), name)
        # updates.quiet() asks page_bus.playing(), whose window is PLAYED_FOR: the rules' QUIET_FOR for sound
        self.assertEqual(page_bus.PLAYED_FOR, rules.QUIET_FOR)
        # boot reads the listener's setting from the same file, with the same default
        self.assertEqual(updates.DEFAULTS["auto_core"], boot.AUTO_CORE)
        self.assertEqual(updates.DEFAULTS["aggressive"], boot.AGGRESSIVE)
        # U25 (#444): how often main is checked, with aggressive updates off and on
        self.assertEqual((updates.EVERY, updates.AGGRESSIVE_EVERY), (rules.CHECK_EVERY, rules.AGGRESSIVE_EVERY))
        self.assertEqual(updates.SETTINGS.relative_to(updates.HERE), boot.SETTINGS)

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
        pattern = re.compile(r"^\s*((?:import|from)\s+updater\b.*)$", re.M)
        for line in ("import updater", "import updater.swap", "import updater as u", "from updater import x",
                     "    from updater.swap import y"):
            self.assertTrue(pattern.findall(line), line)
        for name in files:
            if name.startswith(("tests/", "updater/")):
                continue
            text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
            found = pattern.findall(text)
            if name == "updates.py":   # the restart helper's transaction, only in the helper process (step 14, #581)
                self.assertEqual([line.split("#")[0].strip() for line in found], ["from updater import helper"])
                staged = text[text.index("def _restart_staged("):]
                staged = staged[:staged.index("\ndef ")]
                self.assertIn("from updater import helper", staged)
                continue
            if name == "music.py":   # the one import before the switch: recovery at a worker start
                self.assertEqual([line.split("#")[0].strip() for line in found],
                                 ["from updater import boot as _update_boot"])
                self.assertEqual(re.findall(r"_update_boot\.(\w+)", text), ["recover_at_start"])
                continue
            self.assertEqual(found, [], f"{name} imports updater before the switch (step 19 of #330)")


if __name__ == "__main__":
    unittest.main()
