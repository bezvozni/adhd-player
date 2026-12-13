import json
import tempfile
import unittest

import check_agent_rules as check

GOOD = "Closes #12\n\nПравила: carousel-core-rules v2026-12-06\n"


def event(branch="claude/12-branch-rules", body=GOOD, draft=True, action="opened"):
    return {"action": action, "pull_request": {"head": {"ref": branch}, "body": body, "draft": draft}}


def run(ev):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(ev, f)
    return check.main(f.name)


class Rules(unittest.TestCase):
    def test_good_pr_passes(self):
        self.assertEqual(check.problems(event()), [])
        self.assertEqual(run(event()), 0)

    def test_branch_shapes(self):
        for bad in ("claude/branch-rules", "codex/7/branch-rules", "claude/12-fix", "claude/3/12-branch-rules",
                    "claude/project-thread-a5l36k", "Claude/12-Branch-Rules"):
            self.assertIn("branch", [r for r, _ in check.problems(event(branch=bad))], bad)
        self.assertNotIn("branch", [r for r, _ in check.problems(event(branch="deepseek/24-adr-and-branch-model"))])

    def test_ready_on_open_fails_but_later_edits_do_not(self):
        self.assertIn("draft", [r for r, _ in check.problems(event(draft=False))])
        self.assertEqual(check.problems(event(draft=False, action="edited")), [])

    def test_closes_must_match_branch_issue(self):
        self.assertIn("closes", [r for r, _ in check.problems(event(body=GOOD.replace("#12", "#13")))])
        self.assertIn("closes", [r for r, _ in check.problems(event(body="carousel-core-rules v2026-12-06"))])

    def test_cross_repo_part_of_counts(self):
        body = "Part of bezvozni/agentic-carousel#12\n\ncarousel-core-rules v2026-12-06"
        self.assertEqual(check.problems(event(branch="claude/12-carousel-core-rules", body=body)), [])

    def test_version_required(self):
        self.assertIn("version", [r for r, _ in check.problems(event(body="Closes #12"))])

    def test_stated_deviation_excuses_branch_not_version(self):
        body = GOOD + "\n## Отклонения\n\nВетку задала платформа: claude/project-thread-a5l36k\n"
        self.assertEqual(run(event(branch="claude/project-thread-a5l36k", body=body, draft=False)), 0)
        empty = GOOD + "\n## Отклонения\n\n<!-- нет -->\n"
        self.assertEqual(run(event(branch="claude/project-thread-a5l36k", body=empty)), 1)
        self.assertEqual(run(event(body=body.replace("carousel-core-rules v2026-12-06", ""))), 1)

    def test_stale_version_fails(self):
        rules = [r for r, _ in check.problems(event(), current="2026-12-06c")]
        self.assertIn("version", rules)
        self.assertEqual(check.problems(event(body=GOOD.replace("06\n", "06c\n")), current="2026-12-06c"), [])
        self.assertEqual(check.problems(event(body=GOOD.replace("06\n", "07\n")), current="2026-12-06c"), [])

    def test_current_version_from_files(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write("# X\n<!-- carousel-core-rules v2026-12-06c источник -->\n")
        self.assertEqual(check.current_version(["missing.md", f.name]), "2026-12-06c")
        self.assertIsNone(check.current_version(["missing.md"]))
        ev = event()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as e:
            json.dump(ev, e)
        self.assertEqual(check.main(e.name, f.name), 1)


if __name__ == "__main__":
    unittest.main()
