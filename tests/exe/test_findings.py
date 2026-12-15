"""The machinery around the exe's live tests, checked anywhere (tests/exe/README.md): retries tell a finding from
an unsteady test, a finding becomes one issue, and the live tests never run on a machine where somebody listens."""
import importlib
import inspect
import unittest
from unittest.mock import patch

from tests.exe import findings, live, run
from tests.paths import ROOT


def suite_of(*cases):
    loader = unittest.defaultTestLoader
    return unittest.TestSuite(loader.loadTestsFromTestCase(case) for case in cases)


class Counted:
    calls = {}

    @classmethod
    def count(cls, name):
        cls.calls[name] = cls.calls.get(name, 0) + 1
        return cls.calls[name]


class Samples:
    """Made-up live tests, kept inside this class so that discover does not run them as tests of their own."""

    class Sample(unittest.TestCase):
        def test_passes(self):
            """A test that passes."""

        def test_fails_once(self):
            self.assertGreater(Counted.count("once"), 1, "first try fails")

        def test_always_fails(self):
            Counted.count("always")
            self.fail("the volume did not move")

    class BrokenSetup(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            raise RuntimeError("keys.py did not start")

        def test_never_runs(self):
            pass

    class FailsTwice(unittest.TestCase):
        def tearDown(self):
            self.fail("keys.py did not go back to the default keys")

        def test_sends_too_much(self):
            self.fail("the keys sent a command for a press that is not theirs")


class Retries(unittest.TestCase):
    def setUp(self):
        Counted.calls = {}

    def run_sample(self, *cases):
        loader = unittest.TestLoader()
        with patch.object(loader, "loadTestsFromName", side_effect=lambda name: self.load(name, cases)):
            return run.run_suite(suite_of(*cases), loader)

    @staticmethod
    def load(name, cases):
        for case in cases:
            if name.endswith("." + case.__qualname__):
                return unittest.defaultTestLoader.loadTestsFromTestCase(case)
            for method in unittest.defaultTestLoader.getTestCaseNames(case):
                if name.endswith(f"{case.__qualname__}.{method}"):
                    return unittest.TestSuite([case(method)])
        raise AssertionError("unknown test " + name)

    def test_outcomes_after_retries(self):
        tests = self.run_sample(Samples.Sample)
        by_method = {name.rsplit(".", 1)[-1]: t for name, t in tests.items()}
        self.assertEqual(by_method["test_passes"]["outcome"], "passed")
        self.assertEqual(len(by_method["test_passes"]["attempts"]), 1)
        self.assertEqual(by_method["test_fails_once"]["outcome"], "unsteady")
        self.assertEqual(by_method["test_always_fails"]["outcome"], "failed")
        self.assertEqual(len(by_method["test_always_fails"]["attempts"]), 1 + run.RETRIES)
        self.assertIn("the volume did not move", by_method["test_always_fails"]["attempts"][-1]["error"])
        self.assertEqual(by_method["test_passes"]["title"], "A test that passes.")
        self.assertEqual(by_method["test_always_fails"]["title"], "always fails")

    def test_a_class_that_cannot_start_is_one_finding(self):
        tests = self.run_sample(Samples.BrokenSetup)
        self.assertEqual(len(tests), 1)
        (name, test), = tests.items()
        self.assertTrue(name.endswith("BrokenSetup"))
        self.assertEqual(test["outcome"], "failed")
        self.assertIn("keys.py did not start", test["attempts"][0]["error"])

    def test_the_summary_names_findings_and_unsteady_tests(self):
        report = {"tests": self.run_sample(Samples.Sample)}
        text = run.summary(report)
        self.assertIn("1 passed, 1 failed every time, 1 passed only on a retry, 0 skipped.", text)
        self.assertIn("AssertionError: the volume did not move", text)

    def test_a_failing_body_and_tear_down_keep_both_errors_in_the_log(self):
        report = {"tests": self.run_sample(Samples.FailsTwice)}
        (test,) = report["tests"].values()
        error = test["attempts"][0]["error"]
        self.assertLess(error.index("a press that is not theirs"), error.index("did not go back"))
        full = run.details(report)
        self.assertEqual(full.count("Traceback"), 2 * (1 + run.RETRIES))
        self.assertIn("attempt 3", full)
        self.assertEqual(run.details({"tests": self.run_sample(Samples.BrokenSetup)}).count("--- "), 1 + run.RETRIES)

    def test_outcome_of_attempts(self):
        ok, bad = {"status": "ok"}, {"status": "failed"}
        self.assertEqual(run.outcome([ok]), "passed")
        self.assertEqual(run.outcome([bad, bad, ok]), "unsteady")
        self.assertEqual(run.outcome([bad, {"status": "error"}, bad]), "failed")
        self.assertEqual(run.outcome([{"status": "skipped"}]), "skipped")


def report_with(**outcomes):
    tests = {}
    for key, outcome in outcomes.items():
        attempts = {"passed": [{"status": "ok"}],
                    "unsteady": [{"status": "failed", "error": "AssertionError: late"}, {"status": "ok"}],
                    "failed": [{"status": "failed", "error": "Traceback\n\x1b[31mAssertionError: [] != ['altx']\x1b[0m"}] * 3,
                    }[outcome]
        tests["tests.exe.test_keys_live.PlayerKeys." + key] = {"title": key.replace("_", " "), "outcome": outcome,
                                                               "attempts": attempts}
    return {"tests": tests, "commit": "0123456789abcdef", "run": ""}


class Findings(unittest.TestCase):
    def test_only_failures_and_unsteady_tests_are_findings(self):
        found = findings.findings_from(report_with(a="passed", b="unsteady", c="failed"))
        self.assertEqual([(f["key"].rsplit(".", 1)[-1], f["outcome"]) for f in found], [("b", "unsteady"), ("c", "failed")])
        self.assertEqual(found[1]["failures"], 3)
        self.assertNotIn("\x1b", found[1]["error"])

    def test_a_new_finding_opens_one_issue_with_its_mark(self):
        actions = findings.plan(findings.findings_from(report_with(skip_key="failed")), [], run="https://run")
        self.assertEqual([a["do"] for a in actions], ["open"])
        body = actions[0]["body"]
        self.assertIn(findings.mark("tests.exe.test_keys_live.PlayerKeys.skip_key"), body)
        self.assertIn("AssertionError: [] != ['altx']", body)
        self.assertIn("failed 3 of 3 attempts", body)
        self.assertIn("[this run](https://run)", body)
        self.assertEqual(actions[0]["title"], 'Exe tests: "skip key" fails on Windows')

    def test_a_known_finding_gets_a_comment_and_an_unsteady_one_opens_nothing(self):
        found = findings.findings_from(report_with(known="failed", wobbly="unsteady", wobbly_known="unsteady"))
        open_issues = [{"number": 7, "body": "text " + findings.mark("tests.exe.test_keys_live.PlayerKeys.known")},
                       {"number": 9, "body": findings.mark("tests.exe.test_keys_live.PlayerKeys.wobbly_known")}]
        actions = {a["key"].rsplit(".", 1)[-1]: a for a in findings.plan(found, open_issues)}
        self.assertEqual((actions["known"]["do"], actions["known"]["number"]), ("comment", 7))
        self.assertEqual(actions["wobbly"]["do"], "note")
        self.assertEqual((actions["wobbly_known"]["do"], actions["wobbly_known"]["number"]), ("comment", 9))
        self.assertIn("passed on a retry", actions["wobbly_known"]["body"])

    def test_a_new_issue_goes_to_the_task_loop(self):
        self.assertEqual(findings.LABELS, ("exe-finding", "agent-ready"))

    def test_a_run_opens_a_few_issues_at_most(self):
        found = findings.findings_from(report_with(**{f"k{i}": "failed" for i in range(8)}))
        dos = [a["do"] for a in findings.plan(found, [])]
        self.assertEqual(dos.count("open"), findings.NEW_ISSUES_PER_RUN)
        self.assertEqual(dos.count("wait"), 8 - findings.NEW_ISSUES_PER_RUN)


class OnlyOnACiWindowsMachine(unittest.TestCase):
    """ADR-0007: the live tests press global keys and move the Windows volume. On a PC where somebody listens
    they would skip and pause the music, so they run only on a CI Windows runner with ADHD_EXE_LIVE=1."""

    def live_classes(self):
        for path in sorted((ROOT / "tests" / "exe").glob(run.PATTERN)):
            module = importlib.import_module("tests.exe." + path.stem)
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if issubclass(cls, unittest.TestCase) and cls.__module__ == module.__name__:
                    yield cls

    def test_there_are_live_tests(self):
        self.assertGreaterEqual(len(list(self.live_classes())), 3)

    def test_every_live_test_needs_a_ci_windows_machine(self):
        for cls in self.live_classes():
            with self.subTest(cls=cls.__name__):
                self.assertTrue(getattr(cls, "__unittest_skip__", False) or live.ON_CI_WINDOWS,
                                "a live test class without @live.ONLY_ON_CI")
                if not live.ON_CI_WINDOWS:
                    self.assertIn("ADR-0007", cls.__unittest_skip_why__)

    def test_the_guard_wants_windows_ci_and_the_switch(self):
        source = inspect.getsource(live)
        self.assertIn('sys.platform == "win32"', source)
        self.assertIn('os.environ.get("GITHUB_ACTIONS") == "true"', source)
        self.assertIn('os.environ.get("ADHD_EXE_LIVE") == "1"', source)

    def test_the_workflow_runs_them_on_windows_and_turns_findings_into_issues(self):
        workflow = (ROOT / ".github" / "workflows" / "exe-live.yml").read_text(encoding="utf-8")
        self.assertIn("runs-on: windows-", workflow)
        self.assertIn("ADHD_EXE_LIVE: \"1\"", workflow)
        self.assertIn("python -B -m tests.exe.run", workflow)
        self.assertIn("python -B -m tests.exe.findings", workflow)
        self.assertIn("schedule:", workflow)


if __name__ == "__main__":
    unittest.main()
