"""Run the live tests of the exe, retry what fails, and write down what happened (tests/exe/README.md).

    python -B -m tests.exe.run [--report exe-report.json] [test or class names ...]

A test that fails runs again on its own, up to RETRIES more times. A test that fails every time is a finding: it
makes the run fail, and a scheduled run turns it into an issue (tests/exe/findings.py). A test that passes on a
retry is unsteady: it is in the report and the summary, and it fails nothing. A case marked with live.known is a
known finding while it fails on its rule; one that errs first and fails on its rule on a retry is unsteady, and one
that passes even once is a finding, because its mark has to go.
"""
import argparse
import json
import os
import sys
import time
import traceback
import unittest

from tests.exe import live

RETRIES = 2
PATTERN = "test_*_live.py"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def outcome(attempts):
    """passed, unsteady (failed, then gave its expected result on a retry: a pass, or for a marked case its known
    failure), failed (failed every time, or a marked case passed in any attempt), known (a marked case that failed
    on its rule) or skipped."""
    if not attempts or attempts[0]["status"] == "skipped":
        return "skipped"
    if attempts[0]["status"] == "known":
        return "known"
    if attempts[0]["status"] == "ok":
        return "passed"
    if any(a.get("marked_passed") for a in attempts):
        return "failed"
    return "unsteady" if any(a["status"] in ("ok", "known") for a in attempts[1:]) else "failed"


def target_of(test):
    """The name that loads this test again. A failed setUpClass stands for its whole class."""
    name = test.id()
    if " (" in name and name.endswith(")"):              # unittest's _ErrorHolder: "setUpClass (module.Class)"
        return name[name.index(" (") + 2:-1]
    return name


def title_of(test):
    doc = test.shortDescription() if hasattr(test, "shortDescription") else None
    if doc:
        return doc
    name = test.id().rsplit(".", 1)[-1]
    if name.startswith("test_"):
        return name[5:].replace("_", " ")
    return name


class Recorder(unittest.TestResult):
    """Every test's status, error text and duration, keyed by the name that runs it again."""

    def __init__(self):
        super().__init__()
        self.seen, self._started = {}, {}

    def startTest(self, test):
        super().startTest(test)
        self._started[test.id()] = time.monotonic()

    def _note(self, test, status, error=None, **more):
        seconds = round(time.monotonic() - self._started.get(test.id(), time.monotonic()), 2)
        name = target_of(test)
        before = self.seen.get(name)
        if before and before["status"] in ("failed", "error"):
            # The body failed and then tearDown failed too: keep both, the first one is usually the cause.
            before["error"] = (before["error"] or "") + "\n" + (error or "")
            before.update(more)
            return
        self.seen[name] = dict({"title": title_of(test), "status": status, "error": error, "seconds": seconds}, **more)

    def addSuccess(self, test):
        self._note(test, "ok")

    def addFailure(self, test, err):
        more = {"marked_passed": True} if issubclass(err[0], live.MarkedButPassed) else {}
        self._note(test, "failed", "".join(traceback.format_exception(*err)), **more)

    def addError(self, test, err):
        self._note(test, "error", "".join(traceback.format_exception(*err)))

    def addSubTest(self, test, subtest, err):
        # A failing subtest is the only report of its test: unittest then calls neither addSuccess nor addFailure.
        super().addSubTest(test, subtest, err)
        if err is not None:
            failed = issubclass(err[0], test.failureException)
            self._note(test, "failed" if failed else "error",
                       f"{subtest.id()}\n" + "".join(traceback.format_exception(*err)))

    def addSkip(self, test, reason):
        self._note(test, "skipped", reason)

    def addExpectedFailure(self, test, err):
        method = getattr(test, getattr(test, "_testMethodName", ""), None)
        mark = getattr(method, "known", None)
        more = {"known": list(mark)} if mark else {}
        self._note(test, "known", "".join(traceback.format_exception(*err)), **more)

    def addUnexpectedSuccess(self, test):
        self._note(test, "failed", "passed although it is marked as an expected failure: remove the mark",
                   marked_passed=True)


def run_suite(suite, loader=None, retries=RETRIES):
    """{name: {"title", "outcome", "attempts": [...]}} for every test in `suite`, with retries of what failed."""
    loader = loader or unittest.defaultTestLoader
    first = Recorder()
    suite.run(first)
    tests = {name: {"title": seen["title"], "attempts": [seen]} for name, seen in first.seen.items()}
    for name, entry in tests.items():
        for _ in range(retries):
            if entry["attempts"][-1]["status"] not in ("failed", "error"):
                break
            again = Recorder()
            loader.loadTestsFromName(name).run(again)
            attempt = again.seen.get(name)
            if attempt is None:                           # a class whose setUpClass failed and now passes
                attempt = {"title": entry["title"], "status": "ok" if again.wasSuccessful() else "error",
                           "error": None, "seconds": 0}
            entry["attempts"].append(attempt)
    for entry in tests.values():
        entry["outcome"] = outcome(entry["attempts"])
    return tests


def summary(report):
    """Markdown for the run's summary page."""
    tests = report["tests"]
    count = {k: sum(1 for t in tests.values() if t["outcome"] == k)
             for k in ("passed", "unsteady", "failed", "known", "skipped")}
    lines = ["### The exe on Windows", "",
             f"{count['passed']} passed, {count['failed']} failed every time, {count['unsteady']} passed only on a "
             f"retry, {count['known']} known findings (marked expected failures), {count['skipped']} skipped.", ""]
    if report.get("broken"):
        lines += [f"**The run broke:** {report['broken']}", ""]
    for kind, heading in (("failed", "Failed every time (a finding)"), ("unsteady", "Passed only on a retry"),
                          ("known", "Known findings, still failing as marked")):
        shown = [(name, t) for name, t in sorted(tests.items()) if t["outcome"] == kind]
        if shown:
            lines += [f"**{heading}**", ""]
            for name, t in shown:
                last = next((a["error"] for a in reversed(t["attempts"]) if a["error"]), "") or ""
                why = last.strip().splitlines()[-1] if last.strip() else ""
                mark = next((a["known"] for a in reversed(t["attempts"]) if a.get("known")), None)
                if kind == "known" and mark:
                    why = f"#{mark[0]}: {mark[1]}"
                lines.append(f"- {t['title']} (`{name}`): {why}")
            lines.append("")
    return "\n".join(lines)


def details(report):
    """The whole error of every attempt of what failed, and of every known finding (so the job log shows what its
    rule measured), for the job log (the summary keeps only the last line)."""
    lines = []
    for name, t in sorted(report["tests"].items()):
        if t["outcome"] not in ("failed", "unsteady", "known"):
            continue
        for number, attempt in enumerate(t["attempts"], 1):
            if attempt["error"]:
                lines += [f"--- {name}, attempt {number} ({attempt['seconds']} s)", attempt["error"].rstrip(), ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("names", nargs="*", help="tests or classes to run (default: every live test)")
    parser.add_argument("--report", default="exe-report.json")
    args = parser.parse_args(argv)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    loader = unittest.defaultTestLoader
    names = [n for name in args.names for n in name.split()]
    suite = (loader.loadTestsFromNames(names) if names
             else loader.discover(HERE, pattern=PATTERN, top_level_dir=ROOT))
    report = {"commit": os.environ.get("GITHUB_SHA", ""), "run": os.environ.get("RUN_URL", ""),
              "tests": run_suite(suite, loader)}
    if not report["tests"]:
        report["broken"] = "No live test ran."
    elif os.environ.get("ADHD_EXE_LIVE") == "1" and any(t["outcome"] == "skipped" for t in report["tests"].values()):
        report["broken"] = ("Live tests were skipped on the machine meant to run them (tests/exe/live.py "
                            "ONLY_ON_CI).")
    with open(args.report, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    text = summary(report)
    print(text)
    more = details(report)
    if more:
        print("\n### Errors in full\n\n" + more)
    page = os.environ.get("GITHUB_STEP_SUMMARY")
    if page:
        with open(page, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    if report.get("broken"):
        print(report["broken"], file=sys.stderr)
        return 1
    return 1 if any(t["outcome"] == "failed" for t in report["tests"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
