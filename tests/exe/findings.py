"""Turns a run of the exe's live tests into issues, so that a scheduled run that finds something tells somebody
(tests/exe/README.md):

    python -B -m tests.exe.findings exe-report.json [--dry-run]

A finding is a test that failed every time it ran (tests/exe/run.py retries it), or a run that broke before or
around the tests (no report, no test ran, tests skipped on the runner). A finding that already has an open issue gets
a comment there when its error changed or a day has passed, not on every run; a new one gets an issue, a few per run
at most. An issue closed as not planned or as a duplicate keeps its finding quiet; one closed as fixed that fails
again gets a new issue that names it. A test that passed only on a retry opens nothing, but it is noted on its open
issue, if it has one. findings_from() and plan() are pure and tested offline (tests/exe/test_findings.py); only
main() talks to GitHub, through the gh command.
"""
import datetime
import json
import os
import re
import subprocess
import sys

LABEL = "exe-finding"
# agent-ready hands the issue to the task loop that takes issues to pull requests (agentic-carousel,
# github-workflow/LOOP.md), so a finding is fixed without anybody passing it on.
LABELS = (LABEL, "agent-ready")
NEW_ISSUES_PER_RUN = 5
ERROR_LINES = 40
QUIET_HOURS = 24            # an unchanged finding is told on its issue at most once in this many hours
QUIET_REASONS = ("NOT_PLANNED", "DUPLICATE")
RUN_KEY = "run"             # the finding for a run that broke, not for one test


def mark(key):
    return f"<!-- {LABEL}: {key} -->"


def plain(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def findings_from(report):
    """The tests of a report that failed every time, and those that passed only on a retry; first, if the run
    broke, a finding for the run itself."""
    found = []
    if report.get("broken"):
        found.append({"key": RUN_KEY, "title": "the live job", "outcome": "failed", "attempts": 1, "failures": 1,
                      "error": plain(report["broken"])})
    for name, test in sorted(report.get("tests", {}).items()):
        if test.get("outcome") in ("failed", "unsteady"):
            errors = [plain(a.get("error")) for a in test.get("attempts", []) if a.get("error")]
            found.append({"key": name, "title": test.get("title") or name, "outcome": test["outcome"],
                          "attempts": len(test.get("attempts", [])),
                          "failures": sum(1 for a in test.get("attempts", []) if a.get("status") in ("failed", "error")),
                          "error": errors[-1] if errors else ""})
    return found


def title_of(finding):
    return f'Exe tests: "{finding["title"]}" fails on Windows'


def why_of(finding):
    error = finding["error"].strip().splitlines()
    return error[-1] if error else "no error text"


def when(text):
    try:
        return datetime.datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def told(finding, run="", commit=""):
    error = finding["error"].strip().splitlines()
    why = why_of(finding)
    where = f"[this run]({run})" if run else "a run"
    lines = [f"Seen in {where} of the exe's live tests" + (f" at {commit[:12]}" if commit else "") + ": failed "
             f"{finding['failures']} of {finding['attempts']} attempts.", "",
             f"**What failed:** {why}", "", f"Test: `{finding['key']}`", ""]
    if error:
        lines += ["<details><summary>The error</summary>", "", "```", *error[-ERROR_LINES:], "```", "", "</details>", ""]
    lines += ["Repeat it: Actions, workflow **Exe**, Run workflow, tests `" + finding["key"] + "`. The live tests press "
              "global keys and move the Windows volume, so they run only on a CI Windows machine "
              "(tests/exe/README.md).", ""]
    return "\n".join(lines)


def last_told(issue):
    """The newest text on an issue (its last comment, else its body) and when it was written."""
    comments = issue.get("comments") or []
    if comments:
        return comments[-1].get("body") or "", when(comments[-1].get("createdAt"))
    return issue.get("body") or "", when(issue.get("createdAt"))


def plan(findings, issues, run="", commit="", limit=NEW_ISSUES_PER_RUN, now=None):
    """What to do with each finding, given the exe-finding issues (open and closed):
    comment   on its open issue, when the error changed or QUIET_HOURS passed since it was last told there
    quiet     its open issue was told the same error lately, or it was closed as not planned or a duplicate
    open      a new issue (at most `limit` in a run); after an issue closed as fixed, the new one names it
    note      a test that passed on a retry and has no open issue
    wait      a new finding beyond the limit, left for the next run"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    actions, opened = [], 0
    for finding in findings:
        marked = [i for i in issues if mark(finding["key"]) in (i.get("body") or "")]
        issue = next((i for i in marked if (i.get("state") or "OPEN") == "OPEN"), None)
        closed = sorted((i for i in marked if (i.get("state") or "OPEN") != "OPEN"),
                        key=lambda i: i.get("closedAt") or "", reverse=True)
        if issue:
            text, at = last_told(issue)
            fresh = at is not None and (now - at).total_seconds() < QUIET_HOURS * 3600
            if fresh and f"**What failed:** {why_of(finding)}" in text:
                actions.append({"do": "quiet", "key": finding["key"], "number": issue["number"]})
                continue
            again = "Seen again." if finding["outcome"] == "failed" else "Seen again, and it passed on a retry."
            actions.append({"do": "comment", "number": issue["number"], "key": finding["key"],
                            "body": again + "\n\n" + told(finding, run, commit)})
        elif closed and (closed[0].get("stateReason") or "").upper() in QUIET_REASONS:
            actions.append({"do": "quiet", "key": finding["key"], "number": closed[0]["number"]})
        elif finding["outcome"] != "failed":
            actions.append({"do": "note", "key": finding["key"], "title": title_of(finding)})
        elif opened < limit:
            opened += 1
            before = (f"#{closed[0]['number']} was closed as fixed, and this fails again.\n\n" if closed else "")
            actions.append({"do": "open", "key": finding["key"], "title": title_of(finding),
                            "body": before + told(finding, run, commit) + "Found by the scheduled live tests of the "
                            "exe. A fix makes this test pass; if the test is what is wrong, the fix changes the test "
                            "and says why.\n\n" + mark(finding["key"]) + "\n"})
        else:
            actions.append({"do": "wait", "key": finding["key"], "title": title_of(finding)})
    return actions


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    dry = "--dry-run" in argv
    try:
        with open(argv[0], encoding="utf-8") as f:
            report = json.load(f)
    except (OSError, ValueError) as error:
        report = {"broken": "The job ended before the live tests wrote their report (the build, the sound card or "
                            f"the unpack failed, or the run was cut short): {type(error).__name__}: {error}"}
    run, commit = os.environ.get("RUN_URL", report.get("run", "")), os.environ.get("GITHUB_SHA", report.get("commit", ""))

    def gh(args, stdin=None):
        return subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True, check=True).stdout

    findings = findings_from(report)
    if not findings:
        print("No findings in this report.")
        return 0
    issues = [] if dry else json.loads(gh(["issue", "list", "--label", LABEL, "--state", "all", "--limit", "300",
                                           "--json", "number,body,state,stateReason,createdAt,closedAt,comments"]))
    actions = plan(findings, issues, run, commit)
    if not dry and any(a["do"] == "open" for a in actions):
        gh(["label", "create", LABEL, "--force", "--color", "C5DEF5",
            "--description", "Found by the scheduled live tests of the exe"])
    for action in actions:
        if action["do"] == "open":
            print("New issue:", action["title"])
            if not dry:
                labels = [arg for label in LABELS for arg in ("--label", label)]
                print(gh(["issue", "create", "--title", action["title"], *labels, "--body-file", "-"],
                         action["body"]).strip())
        elif action["do"] == "comment":
            print(f"Seen again, comment on #{action['number']}: {action['key']}")
            if not dry:
                gh(["issue", "comment", str(action["number"]), "--body-file", "-"], action["body"])
        elif action["do"] == "note":
            print("Passed on a retry, no issue:", action["title"])
        elif action["do"] == "quiet":
            print(f"Already told on #{action['number']}, or closed there as not planned: {action['key']}")
        else:
            print(f"Left for the next run ({NEW_ISSUES_PER_RUN} new issues a run at most):", action["title"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
