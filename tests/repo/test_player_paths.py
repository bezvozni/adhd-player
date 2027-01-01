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
from tests.repo.test_music_load_imports import load_time_imports, loaded_files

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
# Files that may still compute their own folder: player_paths itself; the files that run without it (INDEPENDENT:
# keys.py, updates.py, and the desktop/ files keys.py loads, whose HERE is their own folder); desktop/portable.py,
# which computes the player root itself because desktop/__init__.py loads it while it loads, so it must not load
# player_paths either; updater/boot.py, which the exe and the restart helper will start by path in a folder that may
# be half swapped (#435); and the developer tools, which are not part of the player.
OWN_FOLDER = {MODULE, *INDEPENDENT, "desktop/portable.py", "desktop/windows/exe/build.py", "jev_tasks.py",
              "project_board.py", "updater/boot.py"}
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


def tracked_modules():
    """Dotted module name -> path of every tracked production .py file."""
    modules = {}
    for name in tracked():
        if name.endswith(".py") and not name.startswith(NOT_PRODUCTION):
            parts = name[:-len(".py")].split("/")
            if parts[-1] == "__init__":
                parts.pop()
            modules[".".join(parts)] = name
    return modules


def reaches(start, target, modules, read_file):
    """The chain of load-time imports from the file `start` to the file `target`, or None (see
    tests/repo/test_music_load_imports.py for what counts as load time)."""
    by_path = {path: name for name, path in modules.items()}
    chain = {start: [start]}
    todo = [start]
    while todo:
        path = todo.pop(0)
        for name, _ in load_time_imports(read_file(path), by_path.get(path, ""), path.endswith("__init__.py")):
            for module in loaded_files(name, modules):
                found = modules[module]
                if found == target:
                    return chain[path] + [found]
                if found not in chain:
                    chain[found] = chain[path] + [found]
                    todo.append(found)
    return None


def own_folder_lines(path, text):
    """Lines that use __file__ or build a path to music.sqlite: a module computing the player folder or the database
    path itself. A help text or a message that only mentions the file does not count."""
    found = []
    tree = ast.parse(text)
    docs = _docstrings(tree)
    lines = text.splitlines()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Name) and node.id == "__file__") or (
                isinstance(node, ast.Constant) and id(node) not in docs and isinstance(node.value, str)
                and re.fullmatch(r"[\w./\\-]*music\.sqlite", node.value)):    # a path, not a sentence about one
            found.append((node.lineno, f"{path}:{node.lineno}: {lines[node.lineno - 1].strip()}"))
    return [line for _, line in sorted(set(found))]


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

    def test_a_file_that_loads_it_through_another_module_is_found(self):
        modules = {"updates": "updates.py", "page_bus": "page_bus.py", "player_paths": MODULE, "music": "music.py"}
        files = {"updates.py": "import page_bus\ndef log():\n    import music\n",
                 "page_bus.py": "import player_paths\n", "music.py": "import player_paths\n"}
        self.assertEqual(reaches("updates.py", MODULE, modules, files.get), ["updates.py", "page_bus.py", MODULE])
        files["page_bus.py"] = "import json\n"
        self.assertIsNone(reaches("updates.py", MODULE, modules, files.get))   # music only inside a function

    def test_file_and_the_database_name_mark_a_module_computing_its_folder(self):
        text = ('"""Reads cache/music.sqlite."""\nimport os\nHERE = os.path.dirname(os.path.abspath(__file__))\n'
                'DB = os.path.join(player_paths.HERE, "cache", "music.sqlite")\nX = player_paths.DB\n'
                'p.add_argument("--db", help="database (default: cache/music.sqlite)")\nY = "cache/music.sqlite"\n')
        self.assertEqual(own_folder_lines("sc.py", text), [
            "sc.py:3: HERE = os.path.dirname(os.path.abspath(__file__))",
            'sc.py:4: DB = os.path.join(player_paths.HERE, "cache", "music.sqlite")',
            'sc.py:7: Y = "cache/music.sqlite"'])

    def test_imported_modules_reads_every_import(self):
        self.assertEqual(imported_modules("import os\nfrom pathlib import Path\ndef f():\n    import music.x\n"),
                         {"os", "pathlib", "music"})


class TestPlayerPaths(unittest.TestCase):
    def test_the_values_are_the_player_folder_s(self):
        folder = os.path.dirname(os.path.abspath(ROOT / MODULE))     # what the os.path users computed before
        self.assertEqual(player_paths.ROOT, (ROOT / MODULE).resolve().parent)   # what the Path users computed
        self.assertEqual(player_paths.HERE, folder)
        self.assertEqual(player_paths.DB, os.path.join(folder, "cache", "music.sqlite"))
        self.assertEqual(player_paths.WORKER_LOCK, os.path.join(folder, "cache", "worker.lock"))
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
        modules = tracked_modules()
        chains = []
        for path in INDEPENDENT:
            chain = reaches(path, MODULE, modules, lambda name: read(name))
            if chain:
                chains.append(" -> ".join(chain))
        self.assertFalse(chains, f"These files load player_paths while they load ({chains}), but installed exes "
                                 f"start or import them by path from a folder an older update may have left without "
                                 f"it (ADR-0010, rule 1). Keep a copy there and list it in COPIES.")

    def test_no_production_module_computes_the_folder_from_its_own_file(self):
        found = []
        for path in tracked():
            if path.endswith(".py") and not path.startswith(NOT_PRODUCTION) and path not in OWN_FOLDER:
                found += own_folder_lines(path, read(path))
        self.assertFalse(found, "These lines compute the player folder or the database path themselves; take "
                                "player_paths.ROOT, HERE or DB instead (a file that must run without it goes into "
                                "OWN_FOLDER in tests/repo/test_player_paths.py with the reason):\n" + "\n".join(found))

    def test_no_other_production_file_writes_the_port_or_the_lock_name(self):
        sources = {path: read(path) for path in tracked()
                   if path.endswith(".py") and not path.startswith(NOT_PRODUCTION)}
        stray = stray_addresses(sources)
        self.assertFalse(stray, "These lines write the worker's port or lock file name themselves; read "
                                "player_paths.PORT, PLAYER_URL or WORKER_LOCK instead (or, for a file that must run "
                                "without it, list the copy in COPIES):\n" + "\n".join(stray))


if __name__ == "__main__":
    unittest.main()
