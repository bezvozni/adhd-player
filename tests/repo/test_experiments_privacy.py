"""Issue #156: the experiment cards in experiments/ stay fit for a public repository.

A card or the template that lab/new.sh copies into every new card holds no
claude.ai link (artifacts and projects are as private as chats), nothing the
Privacy check flags, and names the PC whose history it uses by role ("ПК
слушателя"), not after a person. A first name elsewhere in the prose or counts
from the listening history cannot be told by a machine: they are on the author
and the reviewer (AGENTS.md, "Nothing personal on GitHub").
"""

import importlib.util
import re
import subprocess
import unittest

from tests.paths import ROOT

SPEC = importlib.util.spec_from_file_location("check_privacy", ROOT / ".github" / "scripts" / "check_privacy.py")
check_privacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_privacy)

CLAUDE_LINK = re.compile(r"(?i)\bclaude\.ai\b")
# "ПК" followed by a capitalised Cyrillic word is a PC named after a person ("ПК <Имени>").
PC_OF_A_PERSON = re.compile(r"\bПК\s+[А-ЯЁ][а-яё]+")


def experiment_texts():
    out = subprocess.run(["git", "ls-files", "-z", "experiments"], cwd=ROOT, capture_output=True, check=True).stdout
    for name in sorted(filter(None, out.decode("utf-8").split("\0"))):
        data = (ROOT / name).read_bytes()
        if b"\0" not in data:
            yield name, data.decode("utf-8", errors="replace")


class ExperimentCards(unittest.TestCase):
    def test_the_template_and_cards_are_checked(self):
        names = [name for name, _ in experiment_texts()]
        self.assertIn("experiments/TEMPLATE.md", names)
        self.assertIn("experiments/2026-12-recommendations/README.md", names)

    def test_no_claude_link_and_nothing_the_privacy_check_flags(self):
        for name, text in experiment_texts():
            with self.subTest(file=name):
                found = [m.group(0) for m in CLAUDE_LINK.finditer(text)]
                found += [kind for kind, _ in check_privacy.findings(text)]
                self.assertEqual(found, [])

    def test_the_pc_is_named_by_role(self):
        for name, text in experiment_texts():
            with self.subTest(file=name):
                self.assertEqual(PC_OF_A_PERSON.findall(text), [], "write 'ПК слушателя'")
        template = (ROOT / "experiments" / "TEMPLATE.md").read_text(encoding="utf-8")
        self.assertIn("ПК слушателя", template)


if __name__ == "__main__":
    unittest.main()
