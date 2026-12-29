"""diversity.py keeps only what the player calls, and its docs name only what it has (#198).

pick() and away() stayed in the module after retention.pick() took over the selection. Nothing called them, yet
the module docstring and dev/SPEC.md still said the player used away() after a skip.
"""

import ast
import re
import subprocess
import unittest

from tests.paths import ROOT

MODULE = ROOT / "diversity.py"


def module_functions():
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    return tree, {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def used_from_diversity(source):
    """Names another module takes from diversity: diversity.name (or an alias) and from diversity import name."""
    tree = ast.parse(source)
    aliases, used = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {alias.asname or alias.name for alias in node.names if alias.name == "diversity"}
        elif isinstance(node, ast.ImportFrom) and node.module == "diversity":
            used |= {alias.name for alias in node.names}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:
            used.add(node.attr)
    return used


def production_sources():
    """Tracked Python outside tests/: a test of a function alone does not keep that function alive."""
    out = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=ROOT, capture_output=True, check=True).stdout
    for name in out.decode("utf-8").split("\0"):
        if name and not name.startswith("tests/") and name != "diversity.py" and (ROOT / name).is_file():
            yield (ROOT / name).read_text(encoding="utf-8")


class DiversityTests(unittest.TestCase):
    def test_every_function_has_a_caller(self):
        _, functions = module_functions()
        called = set()
        for source in production_sources():
            called |= used_from_diversity(source) & functions.keys()
        # A helper counts when a function that is itself called uses it.
        todo = list(called)
        while todo:
            for node in ast.walk(functions[todo.pop()]):
                if isinstance(node, ast.Name) and node.id in functions and node.id not in called:
                    called.add(node.id)
                    todo.append(node.id)
        self.assertTrue(called)
        self.assertEqual(sorted(functions.keys() - called), [], "nothing in the player calls these")

    def test_docs_name_only_functions_it_has(self):
        tree, functions = module_functions()
        # name() in the module docstring, but not other.name() of another module
        named = set(re.findall(r"(?<![\w.])(\w+)\(\)", ast.get_docstring(tree)))
        for doc in ("dev/SPEC.md", "README.md"):
            named |= set(re.findall(r"\bdiversity\.(\w+)\(", (ROOT / doc).read_text(encoding="utf-8")))
        self.assertTrue(named)
        self.assertEqual(sorted(named - functions.keys()), [], "the docs describe functions diversity.py lacks")


if __name__ == "__main__":
    unittest.main()
