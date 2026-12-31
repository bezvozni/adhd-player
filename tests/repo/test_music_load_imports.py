"""No module that music.py loads at start imports music at load time (ADR-0010, #332).

music.py runs as __main__ and becomes `music` only in main(), by `sys.modules.setdefault("music", ...)`. A module
that music.py imports while it loads, before main() runs, and that itself runs `import music` or `from music import
...` at its own load time, finds no `music` yet and loads music.py a second time: a second module with a second
database lock (`music._lock`) and a second set of globals, so two threads that each take "the" lock no longer
exclude each other. An `import music` inside a function is fine: it runs after main() put the alias in place.

The check follows music.py's load-time imports (module-level statements, also inside `if`, `try` and `with`, and the
packages a dotted import loads) through every production file they reach, and fails when one of those files imports
music at load time. It reads source text only and imports nothing. Pure functions first, tested on made-up files.
"""

import ast
import subprocess
import unittest

from tests.paths import ROOT

START = "music"
NOT_PRODUCTION = ("tests/", "dev/", "experiments/", ".github/")


def tracked_modules():
    """Dotted module name -> path of every tracked production .py file ('rules/__init__.py' -> 'rules')."""
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    modules = {}
    for name in out.decode("utf-8").split("\0"):
        if name.endswith(".py") and not name.startswith(NOT_PRODUCTION) and (ROOT / name).is_file():
            parts = name[:-len(".py")].split("/")
            if parts[-1] == "__init__":
                parts.pop()
            modules[".".join(parts)] = name
    return modules


def _is_type_checking(test):
    """True for `if TYPE_CHECKING:` and `if typing.TYPE_CHECKING:`, whose body never runs."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _literal_import(node):
    """The module name in importlib.import_module('x') or __import__('x') with a string literal, or None."""
    if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)):
        return None
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
    return node.args[0].value if name in ("import_module", "__import__") else None


def load_time_imports(source, module, is_package=False):
    """The dotted names a module's load-time code imports, with the line of each: `import` and `from ... import`
    (absolute or relative) and importlib.import_module('x') or __import__('x') with a literal, anywhere that runs
    while the module loads: at module level and inside `if`, `try`, `with`, `for`, `while`, `match` and class bodies,
    but not inside a function or a lambda, and not under `if TYPE_CHECKING:`. A `from X import a` yields X and X.a,
    since a may be a submodule. A relative import that climbs above the top package is left out (Python refuses it).
    Known gap: a function defined here and called at load time is not followed."""
    package = module if is_package else module.rpartition(".")[0]
    found = []

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for default in [*node.args.defaults, *node.args.kw_defaults]:   # defaults run when the def runs
                if default is not None:
                    visit(default)
            for decorator in getattr(node, "decorator_list", []):
                visit(decorator)
            return
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level - 1 >= len(parts):    # no package to climb to: Python refuses the import
                    return
                parts = parts[:len(parts) - (node.level - 1)]
                base = ".".join(part for part in [*parts, base] if part)
            if base:
                found.append((base, node.lineno))
            found.extend((f"{base}.{alias.name}" if base else alias.name, node.lineno) for alias in node.names)
        else:
            name = _literal_import(node)
            if name:
                found.append((name, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in ast.parse(source).body:
        visit(statement)
    return found


def loaded_files(name, modules):
    """The production modules an import of the dotted `name` loads: each package on the way and the deepest module
    that exists ('rules.titles' -> ['rules', 'rules.titles']); none for the standard library and other packages."""
    parts = name.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts) + 1) if ".".join(parts[:end]) in modules]


def second_music_problems(modules, read, start=START):
    """Every production file that music.py's load reaches and that imports music at load time, with the chain of
    imports that reaches it from music.py."""
    chain = {start: [start]}
    todo = [start]
    problems, reported = [], set()
    while todo:
        current = todo.pop(0)
        path = modules[current]
        for name, line in load_time_imports(read(path), current, path.endswith("__init__.py")):
            for target in loaded_files(name, modules):
                if target == start:
                    if current != start and (path, line) not in reported:
                        reported.add((path, line))
                        problems.append(
                            f"{path}:{line} imports music at load time, and music.py loads {path} while it starts "
                            f"({' -> '.join(chain[current])}): music.py runs as __main__ and is `music` only once "
                            f"main() runs, so this import loads music.py a second time, with a second database lock. "
                            f"Move the import into the function that needs it, or take what it needs from a module "
                            f"that does not import music (ADR-0010).")
                elif target not in chain:
                    chain[target] = chain[current] + [target]
                    todo.append(target)
    return problems


class TestLoadTimeImportsReader(unittest.TestCase):
    MODULES = {"music": "music.py", "worklog": "worklog.py", "rules": "rules/__init__.py",
               "rules.titles": "rules/titles.py", "sources": "sources/__init__.py", "player": "player.py"}

    def problems(self, files):
        return second_music_problems(self.MODULES, lambda path: files.get(path, ""))

    def test_imports_in_blocks_count_and_those_in_functions_do_not(self):
        source = ("import os\nimport worklog\ntry:\n    import rules.titles\nexcept ImportError:\n    pass\n"
                  "if True:\n    from sources import x\nwith open('f'):\n    import player\n"
                  "def f():\n    import music\nclass C:\n    def g(self):\n        import music\n")
        names = [name for name, _ in load_time_imports(source, "a")]
        self.assertEqual(names, ["os", "worklog", "rules.titles", "sources", "sources.x", "player"])

    def test_relative_imports_resolve_from_the_package(self):
        self.assertEqual([n for n, _ in load_time_imports("from . import titles\nfrom .. import music\n",
                                                          "rules.evidence")],
                         ["rules", "rules.titles"])        # `..` climbs above the top package: Python refuses it
        self.assertEqual(load_time_imports("from . import music\n", "worklog"), [])
        self.assertEqual([n for n, _ in load_time_imports("from .. import x\n", "a.b.c")], ["a", "a.x"])
        self.assertEqual([n for n, _ in load_time_imports("from .titles import t\n", "rules", is_package=True)],
                         ["rules.titles", "rules.titles.t"])

    def test_class_bodies_loops_match_and_literal_import_calls_run_at_load_time(self):
        source = ("class C:\n    import worklog\nfor _ in [0]:\n    import player\nwhile False:\n    import sources\n"
                  "match 1:\n    case 1:\n        import rules\n"
                  "import importlib\nimportlib.import_module('rules.titles')\nm = __import__('music')\n"
                  "def f(x=__import__('json')):\n    importlib.import_module('player')\n")
        names = [name for name, _ in load_time_imports(source, "a")]
        self.assertEqual(names, ["worklog", "player", "sources", "rules", "importlib", "rules.titles", "music",
                                 "json"])

    def test_imports_under_type_checking_never_run(self):
        source = ("from typing import TYPE_CHECKING\nimport typing\nif TYPE_CHECKING:\n    import music\n"
                  "else:\n    import worklog\nif typing.TYPE_CHECKING:\n    import player\n")
        self.assertEqual([n for n, _ in load_time_imports(source, "a")],
                         ["typing", "typing.TYPE_CHECKING", "typing", "worklog"])

    def test_a_dotted_import_loads_each_package_on_the_way(self):
        self.assertEqual(loaded_files("rules.titles.clean", self.MODULES), ["rules", "rules.titles"])
        self.assertEqual(loaded_files("json.decoder", self.MODULES), [])

    def test_a_load_time_import_of_music_fails_with_its_chain(self):
        [problem] = self.problems({"music.py": "import worklog\nimport rules.titles\n",
                                   "rules/titles.py": "import os\nimport music\n"})
        self.assertIn("rules/titles.py:2 imports music at load time", problem)
        self.assertIn("(music -> rules.titles)", problem)
        self.assertIn("Move the import into the function", problem)

    def test_a_package_that_imports_music_counts_through_its_submodule(self):
        [problem] = self.problems({"music.py": "from rules.titles import clean\n",
                                   "rules/__init__.py": "from music import DB\n"})
        self.assertIn("rules/__init__.py:1", problem)

    def test_an_import_reached_further_down_counts(self):
        [problem] = self.problems({"music.py": "import worklog\n", "worklog.py": "import sources\n",
                                   "sources/__init__.py": "import music as m\n"})
        self.assertIn("(music -> worklog -> sources)", problem)

    def test_a_function_level_import_and_music_itself_pass(self):
        self.assertEqual(self.problems({"music.py": "import music\nimport player\n",
                                        "player.py": "def f():\n    import music\n"}), [])

    def test_a_module_music_py_does_not_load_may_import_music(self):
        self.assertEqual(self.problems({"music.py": "import worklog\n", "player.py": "import music\n"}), [])


class TestMusicLoadImports(unittest.TestCase):
    def test_no_module_music_py_loads_at_start_imports_music(self):
        modules = tracked_modules()
        self.assertIn(START, modules, "music.py is no longer tracked: it must stay at its path (ADR-0010)")
        problems = second_music_problems(modules, lambda path: (ROOT / path).read_text(encoding="utf-8"))
        if problems:
            self.fail("\n\n" + "\n\n".join(problems))


if __name__ == "__main__":
    unittest.main()
