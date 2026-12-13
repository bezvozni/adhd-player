"""Tests live in tests/<area>/ (tests/README.md), so one discover command finds every one of them."""

import subprocess
import unittest

from tests.paths import ROOT, TESTS


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in out.decode("utf-8").split("\0") if name]


class TestLayout(unittest.TestCase):
    def test_no_test_file_outside_tests(self):
        # unittest discover -s tests would silently skip a test_*.py left in the root or beside the code.
        # desktop/test-backend.js belongs to the Electron prototype and runs with its own package.json.
        # .github/scripts/ holds the carousel CI templates with their own test, kept byte-identical to the
        # source repository; tests.yml runs it separately (test_ci_runs_the_tests_folder).
        stray = [name for name in tracked()
                 if name.rsplit("/", 1)[-1].startswith("test_") and not name.startswith(("tests/", ".github/scripts/"))]
        self.assertEqual(stray, [], "move these into tests/<area>/")

    def test_every_test_folder_is_a_package(self):
        # Discover skips a folder without __init__.py without any warning: its tests would never run.
        for folder in sorted(p for p in TESTS.rglob("*") if p.is_dir() and p.name != "__pycache__"):
            if any(folder.glob("test_*.py")):
                with self.subTest(folder=folder.relative_to(ROOT).as_posix()):
                    self.assertTrue((folder / "__init__.py").is_file())

    def test_ci_runs_the_tests_folder(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn('unittest discover -s tests -t . -p "test_*.py"', workflow)
        if any((ROOT / ".github" / "scripts").glob("test_*.py")):
            self.assertIn('unittest discover -s .github/scripts -p "test_*.py"', workflow)
        for script in sorted(TESTS.rglob("test_*.cjs")):
            with self.subTest(script=script.name):
                self.assertIn("node " + script.relative_to(ROOT).as_posix(), workflow)


if __name__ == "__main__":
    unittest.main()
