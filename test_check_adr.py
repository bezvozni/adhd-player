"""Tests for .github/scripts/check_adr.py (the ADR CI check), kept at the root so unittest discover runs them."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".github" / "scripts"))

import tempfile
import unittest
from pathlib import Path

import check_adr

ADR = """# ADR-0001: Something

- **Status:** {status}
- **Date:** 2026-12-06

## Decision

Do it.

## Verification

{verification}
"""


class CheckAdrTest(unittest.TestCase):
    def repo(self, status="Accepted", verification="- `tests/test_x.py` — guard", listed=True):
        root = Path(tempfile.mkdtemp())
        (root / "docs/adr").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "tests/test_x.py").write_text("", encoding="utf-8")
        (root / "docs/adr/0000-template.md").write_text("## Verification\n`tests/...`", encoding="utf-8")
        (root / "docs/adr/0001-something.md").write_text(
            ADR.format(status=status, verification=verification), encoding="utf-8")
        row = "| [ADR-0001](0001-something.md) | Accepted | x | y |" if listed else ""
        (root / "docs/adr/README.md").write_text(f"# ADR\n{row}\n", encoding="utf-8")
        return root

    def test_consistent(self):
        self.assertEqual(check_adr.check(self.repo())[0], [])

    def test_missing_file(self):
        errors, _ = check_adr.check(self.repo(verification="- `tests/gone.py` — x"))
        self.assertTrue(any("missing file tests/gone.py" in e for e in errors))

    def test_not_listed(self):
        errors, _ = check_adr.check(self.repo(listed=False))
        self.assertTrue(any("not listed" in e for e in errors))

    def test_accepted_without_checks(self):
        errors, _ = check_adr.check(self.repo(verification="- manual review"))
        self.assertTrue(any("names no test" in e for e in errors))

    def test_proposed_without_checks_ok(self):
        self.assertEqual(check_adr.check(self.repo("Proposed", "- later"))[0], [])

    def test_guard_names_and_test_ids(self):
        verification = "- `check.py` (`stray_test_file`)\n- `tests/test_x.py::test_a`"
        root = self.repo(verification=verification)
        (root / "check.py").write_text("", encoding="utf-8")
        self.assertEqual(check_adr.check(root)[0], [])

    def test_no_adr_dir(self):
        errors, notes = check_adr.check(Path(tempfile.mkdtemp()))
        self.assertEqual(errors, [])
        self.assertTrue(notes)


if __name__ == "__main__":
    unittest.main()
