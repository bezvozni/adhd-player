"""Tests live in tests/<area>/ (tests/README.md), so one discover command finds every one of them."""

import ast
import re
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

    def test_a_test_file_run_directly_runs_all_its_tests(self):
        # unittest.main() collects only the classes defined above it: a mid-file __main__ block made
        # `python tests/audio/test_drive_audio.py` report OK on 20 of its 32 tests.
        for name in tracked():
            if not (name.startswith("tests/") and name.rsplit("/", 1)[-1].startswith("test_") and name.endswith(".py")):
                continue
            body = ast.parse((ROOT / name).read_text(encoding="utf-8")).body
            main = [index for index, node in enumerate(body)
                    if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)]
            if main:
                with self.subTest(file=name):
                    self.assertEqual(main, [len(body) - 1], "move the __main__ block to the end of the file")

    def test_ci_runs_the_tests_folder(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn('unittest discover -s tests -t . -p "test_*.py"', workflow)
        if any((ROOT / ".github" / "scripts").glob("test_*.py")):
            self.assertIn('unittest discover -s .github/scripts -p "test_*.py"', workflow)
        for script in sorted(TESTS.rglob("test_*.cjs")):
            with self.subTest(script=script.name):
                self.assertIn("node " + script.relative_to(ROOT).as_posix(), workflow)

    def test_ci_runs_the_visual_tests(self):
        # tests/visual is a Playwright project with its own workflow (ADR-0006): every pull request, main, a schedule.
        workflow = (ROOT / ".github" / "workflows" / "visual.yml").read_text(encoding="utf-8")
        for wanted in ("pull_request:", "branches: [main]", "schedule:", "working-directory: tests/visual",
                       "npx playwright test --shard="):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, workflow)

    def test_every_visual_state_has_its_baselines(self):
        # A state without a baseline has nothing to be compared with, and a baseline without a state is never looked at.
        visual = TESTS / "visual"
        states = re.findall(r"player\.check\('([a-z0-9-]+)'", (visual / "states.spec.mjs").read_text(encoding="utf-8"))
        # The windows the states run in: a project with its own testMatch (the layout measure, #378) takes no pictures.
        windows = re.findall(r"\{ name: '([a-z]+)'(?!, testMatch)", (visual / "playwright.config.mjs").read_text(encoding="utf-8"))
        self.assertTrue(states and windows)
        self.assertEqual(len(states), len(set(states)), "two states share one picture name")
        wanted = {f"tests/visual/baselines/{window}/{state}.png" for window in windows for state in states}
        have = {name for name in tracked() if name.startswith("tests/visual/baselines/")}
        self.assertEqual(sorted(wanted - have), [], "record these with --update-snapshots")
        self.assertEqual(sorted(have - wanted), [], "no state uses these pictures")


if __name__ == "__main__":
    unittest.main()
