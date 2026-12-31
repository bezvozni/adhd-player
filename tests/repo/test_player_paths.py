"""The player folder, the database path, the worker's lock and its port live in player_paths.py (#337, ADR-0010).

The copies that must stay (the compiled exe, and the files that run without player_paths because installed exes start
them by path or import them: keys.py, updates.py and the OS adapter desktop/__init__.py, which keys.py loads through
desktop.windows.volume) are read here as text and must name the same address. Nothing is imported but player_paths.
"""

import ast
import os
import re
import subprocess
import unittest

import player_paths
from tests.paths import ROOT

MODULE = "player_paths.py"
STANDARD_LIBRARY_ONLY = {"os", "pathlib"}

# Every copy of the worker's address outside player_paths, with the pattern that reads it and why it is a copy.
COPIES = {
    "desktop/windows/exe/Shell.cs": (r'PlayerUrl\s*=\s*"([^"]+)"', "the exe is compiled once and keeps its own"),
    "desktop/windows/hotkeys/keys.py": (r'^PLAYER\s*=\s*"([^"]+)"', "installed exes start keys.py by path"),
    "updates.py": (r'^PING\s*=\s*"([^"]+)"', "a worker that has just updated starts updates.py by path"),
    "desktop/__init__.py": (r'^PLAYER_URL\s*=\s*"([^"]+)"', "keys.py loads it through desktop.windows.volume"),
}
# Files that must not import player_paths (ADR-0010, rule 1): they run where an older player folder may lack it.
INDEPENDENT = ("desktop/windows/hotkeys/keys.py", "updates.py", "desktop/__init__.py", "desktop/windows/__init__.py",
               "desktop/windows/volume.py")
# A literal port or lock file name in the player's own Python code, outside player_paths.py and COPIES, is a new copy.
ADDRESS = re.compile(r"\b8791\b|worker\.lock")
NOT_PRODUCTION = ("tests/", "dev/", "experiments/", ".github/")


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in out.decode("utf-8").split("\0") if name and (ROOT / name).is_file()]


def imported_modules(source):
    """The top-level names of every module a Python source imports, anywhere in it (absolute imports only)."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return names


def copy_problems(sources, url, copies=COPIES):
    """Each copy whose address is missing or differs from player_paths' url."""
    problems = []
    for path, (pattern, why) in copies.items():
        found = re.search(pattern, sources.get(path, ""), re.M)
        if not found:
            problems.append(f"{path} no longer holds its copy of the worker's address (pattern {pattern}): if it "
                            f"moved, update COPIES in tests/repo/test_player_paths.py.")
        elif found.group(1).rstrip("/") != url.rstrip("/") and not found.group(1).startswith(url):
            problems.append(f"{path} names {found.group(1)}, but player_paths.PLAYER_URL is {url}. Both must change "
                            f"together ({why}).")
    return problems


def _docstrings(tree):
    """The string constants that are docstrings (first statement of a module, class or function)."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def stray_addresses(sources):
    """Lines of production Python, other than player_paths.py and the listed copies, whose code (not a comment or a
    docstring) writes the port 8791 or the worker's lock file name instead of reading player_paths."""
    found = []
    for path, text in sorted(sources.items()):
        if path == MODULE or path in COPIES:
            continue
        tree = ast.parse(text)
        docs = _docstrings(tree)
        lines = text.splitlines()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or id(node) in docs:
                continue
            if node.value == 8791 or (isinstance(node.value, str) and ADDRESS.search(node.value)):
                found.append(f"{path}:{node.lineno}: {lines[node.lineno - 1].strip()}")
    return found


class TestReaders(unittest.TestCase):
    URL = "http://127.0.0.1:8791/"

    def test_a_copy_with_another_port_or_none_fails(self):
        sources = {"a.cs": 'const string PlayerUrl = "http://127.0.0.1:8792/";', "b.py": 'PING = "x"'}
        copies = {"a.cs": (r'PlayerUrl\s*=\s*"([^"]+)"', "compiled"), "b.py": (r'^PLAYER\s*=\s*"([^"]+)"', "by path")}
        problems = copy_problems(sources, self.URL, copies)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("a.cs names http://127.0.0.1:8792/", problems[0])
        self.assertIn("b.py no longer holds its copy", problems[1])

    def test_a_copy_with_or_without_the_slash_or_with_a_path_passes(self):
        sources = {"a": 'PLAYER = "http://127.0.0.1:8791"', "b": 'PING = "http://127.0.0.1:8791/api/ping"'}
        copies = {"a": (r'^PLAYER\s*=\s*"([^"]+)"', ""), "b": (r'^PING\s*=\s*"([^"]+)"', "")}
        self.assertEqual(copy_problems(sources, self.URL, copies), [])

    def test_a_literal_port_or_lock_name_in_code_is_a_stray_copy(self):
        sources = {"x.py": '"""Serves 127.0.0.1:8791 and holds worker.lock."""\nURL = "http://127.0.0.1:8791/"\n'
                           '# 8791 in a comment\ndef f():\n    """worker.lock in a docstring"""\n    return 8791\n',
                   "y.py": 'LOCK = os.path.join(HERE, "cache", "worker.lock")\n', MODULE: "PORT = 8791\n"}
        self.assertEqual(stray_addresses(sources), ['x.py:2: URL = "http://127.0.0.1:8791/"', 'x.py:6: return 8791',
                                                    'y.py:1: LOCK = os.path.join(HERE, "cache", "worker.lock")'])

    def test_imported_modules_reads_every_import(self):
        self.assertEqual(imported_modules("import os\nfrom pathlib import Path\ndef f():\n    import music.x\n"),
                         {"os", "pathlib", "music"})


class TestPlayerPaths(unittest.TestCase):
    def test_the_values_are_the_player_folder_s(self):
        self.assertEqual(player_paths.ROOT, ROOT.resolve())
        self.assertEqual(player_paths.HERE, str(ROOT.resolve()))
        self.assertEqual(player_paths.DB, os.path.join(str(ROOT.resolve()), "cache", "music.sqlite"))
        self.assertEqual(player_paths.WORKER_LOCK, os.path.join(str(ROOT.resolve()), "cache", "worker.lock"))
        self.assertEqual(player_paths.PLAYER_URL, f"http://127.0.0.1:{player_paths.PORT}/")

    def test_it_imports_only_the_standard_library(self):
        extra = imported_modules(read(MODULE)) - STANDARD_LIBRARY_ONLY
        self.assertFalse(extra, f"{MODULE} imports {sorted(extra)}: it must import nothing from the player, so every "
                                f"module, also one music.py loads at start, may use it (ADR-0010).")

    def test_the_copies_name_the_same_address(self):
        sources = {path: read(path) for path in COPIES}
        problems = copy_problems(sources, player_paths.PLAYER_URL)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_files_started_by_path_do_not_import_it(self):
        users = [path for path in INDEPENDENT if "player_paths" in imported_modules(read(path))]
        self.assertFalse(users, f"{users} import player_paths, but installed exes start or import them by path from "
                                f"a folder an older update may have left without it (ADR-0010, rule 1). Keep a copy "
                                f"there and list it in COPIES.")

    def test_no_other_production_file_writes_the_port_or_the_lock_name(self):
        sources = {path: read(path) for path in tracked()
                   if path.endswith(".py") and not path.startswith(NOT_PRODUCTION)}
        stray = stray_addresses(sources)
        self.assertFalse(stray, "These lines write the worker's port or lock file name themselves; read "
                                "player_paths.PORT, PLAYER_URL or WORKER_LOCK instead (or, for a file that must run "
                                "without it, list the copy in COPIES):\n" + "\n".join(stray))


if __name__ == "__main__":
    unittest.main()
