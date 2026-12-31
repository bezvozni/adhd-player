"""Module boundaries (#335): every production file has a module, and modules import only what the module map allows.

The map is tests/repo/module_map.py (the plan in #14 that the owner approved on 2026-12-31). This file checks:

- every production Python file has a module in HOME, and HOME names no file that is gone;
- an import from a file of one module into a file of another is allowed by ALLOWED or listed in KNOWN_CROSSINGS,
  compared module by module, so a new import between two modules that already talk is fine; a listed crossing that
  no longer occurs must be deleted from the list (it only shrinks);
- the UI blocks (ui/*.js) reference no worker path (/api/...) beyond the ones UI_KNOWN_CALLS lists today, which also
  only shrinks;
- the keys reach the exe only through the named events in KEYS_TO_SHELL_EVENTS, and the exe waits on those names.

Each check is a pure function tested here on small made-up inputs, plus one test that runs it on the repository.
"""

import ast
import re
import subprocess
import unittest

from tests.paths import ROOT
from tests.repo import module_map

MAP = "tests/repo/module_map.py"
NOT_PRODUCTION = ("tests/", "dev/", "experiments/", ".github/")
KEYS = "desktop/windows/hotkeys/keys.py"
EXE = "desktop/windows/exe/"


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in out.decode("utf-8").split("\0") if name and (ROOT / name).is_file()]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


# ---- Python imports ---------------------------------------------------------------------------------------------

def production_files(names):
    """The production Python files among tracked paths: *.py outside tests/, dev/, experiments/ and .github/."""
    return sorted(name for name in names if name.endswith(".py") and not name.startswith(NOT_PRODUCTION))


def dotted(path):
    """'desktop/windows/volume.py' -> 'desktop.windows.volume'; 'rules/__init__.py' -> 'rules'."""
    parts = path[:-len(".py")].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def resolve(name, modules):
    """The production module an import of `name` loads: the longest dotted prefix of it that is a production file,
    or None for the standard library and third-party packages."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        if ".".join(parts[:end]) in modules:
            return ".".join(parts[:end])
    return None


def _absolute(path, level, name):
    """A relative import (`from ..x import y` is level 2, name 'x') as an absolute dotted name, or None when it
    climbs above the top."""
    package = dotted(path).split(".") if path.endswith("/__init__.py") else dotted(path).split(".")[:-1]
    if level - 1 > len(package):
        return None
    base = package[:len(package) - (level - 1)]
    return ".".join(base + ([name] if name else [])) or None


def _literal_import(node):
    """The module name in importlib.import_module('x') or __import__('x'), or None."""
    if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)):
        return None
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
    return node.args[0].value if name in ("import_module", "__import__") else None


def imports(path, source, modules):
    """(line, module) for each production module a Python file imports: imports at module level and inside functions
    alike, relative imports resolved, `from pkg import sub` as pkg.sub when that is a file, and
    importlib.import_module('literal'). Standard library and third-party imports are left out."""
    found = []

    def add(line, name):
        target = resolve(name, modules) if name else None
        if target and (line, target) not in found:
            found.append((line, target))

    for node in ast.walk(ast.parse(source, filename=path)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(node.lineno, alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = _absolute(path, node.level, node.module) if node.level else node.module
            if base is None:
                continue
            for alias in node.names:
                sub = base + "." + alias.name
                add(node.lineno, sub if sub in modules else base)
        else:
            name = _literal_import(node)
            if name and name.startswith("."):
                level = len(name) - len(name.lstrip("."))
                name = _absolute(path, level, name.lstrip(".") or None)
            if name:
                add(node.lineno, name)
    return sorted(found)


def file_imports(sources):
    """(importer file, line, imported file) for every import between production files; sources: {path: text}."""
    by_module = {dotted(path): path for path in sources}
    edges = []
    for path, source in sorted(sources.items()):
        for line, target in imports(path, source, by_module):
            if by_module[target] != path:
                edges.append((path, line, by_module[target]))
    return edges


def crossings(edges, home):
    """{(importer module, imported module): [(importer file, line, imported file), ...]} for the imports between two
    different modules. Files without a module are left out (map_problems reports them)."""
    found = {}
    for importer, line, imported in edges:
        a, b = home.get(importer), home.get(imported)
        if a and b and a != b:
            found.setdefault((a, b), []).append((importer, line, imported))
    return found


def boundary_problems(found, allowed, known):
    """What is wrong with the imports between modules: a crossing that neither ALLOWED nor KNOWN_CROSSINGS has, a
    listed crossing that is gone, and a listed crossing that ALLOWED already allows."""
    problems = []
    for (a, b), where in sorted(found.items()):
        if b in allowed.get(a, ()) or (a, b) in known:
            continue
        lines = "\n".join(f"    {importer}:{line} imports {imported} (module {b})"
                          for importer, line, imported in where)
        may = ", ".join(sorted(allowed.get(a, ()))) or "nothing"
        problems.append(
            f"Module {a} imports module {b}, which ALLOWED['{a}'] in {MAP} does not allow:\n{lines}\n"
            f"  Route the call through a module that {a} may import ({may}), or, if the owner agreed to the new link, "
            f"add '{b}' to ALLOWED['{a}'] in {MAP} with a comment saying why. Do not add it to KNOWN_CROSSINGS: that "
            f"list only records crossings that existed when the map was made (#335).")
    for a, b in sorted(known):
        if (a, b) not in found:
            problems.append(
                f"('{a}', '{b}') in KNOWN_CROSSINGS in {MAP}: the crossing is gone (no file of {a} imports a file of "
                f"{b} any more): delete it from KNOWN_CROSSINGS, so it cannot come back unnoticed.")
        if b in allowed.get(a, ()):
            problems.append(
                f"('{a}', '{b}') is in KNOWN_CROSSINGS and ALLOWED['{a}'] allows '{b}' in {MAP}: an allowed link is "
                f"not a crossing: delete it from KNOWN_CROSSINGS.")
    return problems


def map_problems(production, modules, home, mixed, allowed, known):
    """What is wrong with the map itself: a production file without a module, an entry for a file that is gone, a
    name that is not a module, a module without an ALLOWED row, and a module allowed to import the developer tools."""
    problems = []
    for path in production:
        if path not in home:
            problems.append(
                f"{path} is a production Python file without a module. Every new file gets a module: add it to HOME "
                f"in {MAP} (MODULES there lists the modules; a file that holds parts of several goes to the module of "
                f"its main job, and MIXED lists the others).")
    for path in sorted(set(home) - set(production)):
        problems.append(f"HOME in {MAP} lists {path}, which is not a tracked production Python file any more: delete "
                        f"its entry (and its MIXED entry, if any).")
    for path, module in sorted(home.items()):
        if module not in modules:
            problems.append(f"HOME['{path}'] in {MAP} is '{module}', which is not a key of MODULES.")
    for path, others in sorted(mixed.items()):
        if path not in home:
            problems.append(f"MIXED in {MAP} lists {path}, which has no HOME entry: delete it or add it to HOME.")
        for module in others:
            if module not in modules:
                problems.append(f"MIXED['{path}'] in {MAP} names '{module}', which is not a key of MODULES.")
            if module == home.get(path):
                problems.append(f"MIXED['{path}'] in {MAP} names its own HOME module '{module}': list only the others.")
    for module in sorted(set(modules) - set(allowed)):
        problems.append(f"ALLOWED in {MAP} has no row for module '{module}': add one (an empty set if it may import "
                        f"nothing).")
    for module, targets in sorted(allowed.items()):
        for target in sorted({module, *targets}):
            if target not in modules:
                problems.append(f"ALLOWED['{module}'] in {MAP} names '{target}', which is not a key of MODULES.")
        if module != "tools" and "tools" in targets:
            problems.append(f"ALLOWED['{module}'] in {MAP} allows 'tools': nothing in the player imports the "
                            f"developer tools; take 'tools' out.")
    for pair in sorted(known):
        for module in pair:
            if module not in modules:
                problems.append(f"KNOWN_CROSSINGS in {MAP} has {pair}: '{module}' is not a key of MODULES.")
    return problems


# ---- UI blocks --------------------------------------------------------------------------------------------------

_WORD = re.compile(r"[A-Za-z0-9_$]+")
# After these a "/" starts a regular expression literal; after a name, a number or ")" it divides.
_BEFORE_REGEX = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORDS = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "yield",
                "await", "instanceof"}
_API = re.compile(r"/api(?:/[A-Za-z0-9_\-./]*)?(?![A-Za-z0-9_])")


def js_strings(source):
    """(line, text) of each string literal and each literal part of a template literal in JavaScript source.
    Comments and regular expression literals are skipped, so a worker path named in a comment is not a call."""
    found, n, i = [], len(source), 0
    open_expressions = []          # one brace depth per `${` of a template that is open
    last = ""                      # the last token in code: a punctuation character or a word

    def line_at(index):
        return source.count("\n", 0, index) + 1

    def template_part(start):
        """Read a template's text from `start` up to its closing backquote or its next `${`."""
        j = start
        while j < n:
            if source[j] == "\\":
                j += 2
            elif source[j] == "`":
                found.append((line_at(start), re.sub(r"\\(.)", r"\1", source[start:j])))
                return j + 1, False
            elif source.startswith("${", j):
                found.append((line_at(start), re.sub(r"\\(.)", r"\1", source[start:j])))
                return j + 2, True
            else:
                j += 1
        found.append((line_at(start), source[start:]))
        return n, False

    while i < n:
        c = source[i]
        if c.isspace():
            i += 1
        elif source.startswith("//", i):
            end = source.find("\n", i)
            i = n if end < 0 else end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c in "'\"":
            j = i + 1
            while j < n and source[j] not in (c, "\n"):
                j += 2 if source[j] == "\\" else 1
            found.append((line_at(i), re.sub(r"\\(.)", r"\1", source[i + 1:j])))
            i, last = j + 1, "string"
        elif c == "`":
            i, opened = template_part(i + 1)
            if opened:
                open_expressions.append(0)
            last = "string"
        elif c == "}" and open_expressions and open_expressions[-1] == 0:
            open_expressions.pop()
            i, opened = template_part(i + 1)
            if opened:
                open_expressions.append(0)
            last = "string"
        elif c == "/" and (last == "" or last in _BEFORE_REGEX or last in _REGEX_WORDS):
            j, in_class = i + 1, False
            while j < n and source[j] != "\n":
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == "[":
                    in_class = True
                elif source[j] == "]":
                    in_class = False
                elif source[j] == "/" and not in_class:
                    break
                j += 1
            i = j + 1
            while i < n and (source[i].isalnum() or source[i] == "_"):
                i += 1
            last = "regex"
        else:
            word = _WORD.match(source, i)
            if word:
                last, i = word.group(), word.end()
                continue
            if open_expressions and c == "{":
                open_expressions[-1] += 1
            elif open_expressions and c == "}":
                open_expressions[-1] -= 1
            last, i = c, i + 1
    return found


def api_paths(source):
    """{worker path: [lines]} for each /api/... path in a string of JavaScript source (query strings dropped)."""
    paths = {}
    for line, text in js_strings(source):
        for match in _API.finditer(text):
            paths.setdefault(match.group(), [])
            if line not in paths[match.group()]:
                paths[match.group()].append(line)
    return paths


def ui_problems(found, known):
    """found: {ui file: {path: [lines]}} for every tracked ui/*.js file; known: UI_KNOWN_CALLS."""
    problems = []
    for name, paths in sorted(found.items()):
        listed = known.get(name, set())
        for path, lines in sorted(paths.items()):
            if path not in listed:
                at = ", ".join(f"{name}:{line}" for line in lines)
                problems.append(
                    f"{at} references the worker path {path}. UI blocks only show state and send nothing to the "
                    f"worker (#335; ui/README.md): give the block what it needs from the page through BLOCK_HOSTS in "
                    f"player.html, or, if the owner agreed, add '{path}' to UI_KNOWN_CALLS['{name}'] in {MAP}.")
        for path in sorted(listed - set(paths)):
            problems.append(f"UI_KNOWN_CALLS['{name}'] in {MAP} lists {path}, but {name} no longer references it: the "
                            f"call is gone: delete it from UI_KNOWN_CALLS, so it cannot come back unnoticed.")
    for name, listed in sorted(known.items()):
        if name not in found:
            problems.append(f"UI_KNOWN_CALLS in {MAP} has an entry for {name}, which is not a tracked ui/*.js file: "
                            f"delete the entry.")
        elif not listed:
            problems.append(f"UI_KNOWN_CALLS['{name}'] in {MAP} is empty: delete the entry (a block has one only while "
                            f"it references worker paths).")
    return problems


# ---- named events between the keys and the exe ------------------------------------------------------------------

def python_strings(source):
    """Every string constant in Python source, with escapes decoded ("Local\\\\X" and r"Local\\X" alike)."""
    return {node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant)
            and isinstance(node.value, str)}


_CS_STRING = re.compile(r'@"((?:[^"]|"")*)"|"((?:[^"\\\n]|\\.)*)"')


def csharp_strings(source):
    """Every string literal in C# source, decoded: @"Local\\X" (verbatim, "" is a quote) and "Local\\\\X" alike."""
    escapes = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}
    out = []
    for verbatim, regular in _CS_STRING.findall(source):
        if verbatim or not regular:
            out.append(verbatim.replace('""', '"'))
        else:
            out.append(re.sub(r"\\(.)", lambda m: escapes.get(m.group(1), m.group(1)), regular))
    return out


def csharp_waited_events(source):
    """The names of the named events a C# file opens with new EventWaitHandle(..., "name") or
    EventWaitHandle.OpenExisting("name")."""
    names = set()
    for call in re.finditer(r"new\s+EventWaitHandle\s*\(([^;]*?)\)\s*;|EventWaitHandle\.OpenExisting\s*\(([^)]*)\)",
                            source):
        names.update(csharp_strings(call.group(1) or call.group(2)))
    return names


def kernel_names(strings):
    """The names of Windows kernel objects (Local\\... or Global\\...) among decoded strings."""
    return {text for text in strings if re.fullmatch(r"(Local|Global)\\[A-Za-z0-9_.-]+", text)}


def event_problems(keys_strings, exe_waits, exe_strings, events):
    """keys_strings: decoded strings of keys.py; exe_waits: event names the exe sources wait on; exe_strings: every
    decoded string of the exe sources; events: KEYS_TO_SHELL_EVENTS."""
    problems = []
    for name in sorted(events):
        if name not in keys_strings:
            problems.append(f"{KEYS} no longer names the event {name} from KEYS_TO_SHELL_EVENTS in {MAP}: the exe "
                            f"waits on it to show the window while both keys are held. Spell it the same in both, or "
                            f"change KEYS_TO_SHELL_EVENTS and the exe together.")
        if name not in exe_waits:
            problems.append(f"No exe source in {EXE}*.cs waits on the event {name} (new EventWaitHandle with that "
                            f"name) from KEYS_TO_SHELL_EVENTS in {MAP}: the keys signal it and nothing would answer. "
                            f"Spell it the same in both, or change KEYS_TO_SHELL_EVENTS and {KEYS} together.")
    for name in sorted(kernel_names(keys_strings) & set(exe_strings) - set(events)):
        problems.append(f"{KEYS} and the exe sources in {EXE} both name the kernel object {name}, which is not in "
                        f"KEYS_TO_SHELL_EVENTS in {MAP}: a new link from the keys to the shell that bypasses core. "
                        f"The keys send commands to core; if the owner agreed to the new link, add it to "
                        f"KEYS_TO_SHELL_EVENTS.")
    return problems


# ---- the checks on made-up inputs -------------------------------------------------------------------------------

class TestImportsOnMadeUpFiles(unittest.TestCase):
    MODULES = {"music", "player", "desktop", "desktop.windows", "desktop.windows.volume", "sources", "sources.tiktok",
               "rules", "rules.titles"}

    def targets(self, path, source):
        return imports(path, source, self.MODULES)

    def test_module_level_and_function_level_imports_both_count(self):
        source = "import os\nimport music\n\ndef f():\n    import player\n    from json import loads\n"
        self.assertEqual(self.targets("a.py", source), [(2, "music"), (5, "player")])

    def test_a_dotted_import_loads_its_deepest_production_file(self):
        self.assertEqual(self.targets("a.py", "import desktop.windows.volume\n"), [(1, "desktop.windows.volume")])
        self.assertEqual(self.targets("a.py", "from desktop.windows.volume import set_system_volume\n"),
                         [(1, "desktop.windows.volume")])

    def test_from_a_package_import_a_submodule_is_that_file(self):
        self.assertEqual(self.targets("a.py", "from sources import tiktok, NAME\n"),
                         [(1, "sources"), (1, "sources.tiktok")])
        self.assertEqual(self.targets("a.py", "from music import db\n"), [(1, "music")])

    def test_relative_imports_resolve_from_the_file_s_package(self):
        self.assertEqual(self.targets("desktop/__init__.py", "from .windows import NO_WINDOW\n"),
                         [(1, "desktop.windows")])
        self.assertEqual(self.targets("desktop/windows/hotkeys/keys.py", "from .. import volume\n"),
                         [(1, "desktop.windows.volume")])
        self.assertEqual(self.targets("rules/vocal.py", "from . import titles\nfrom .titles import x\n"),
                         [(1, "rules.titles"), (2, "rules.titles")])
        self.assertEqual(self.targets("music.py", "from .... import nothing\n"), [])

    def test_import_module_with_a_literal_counts(self):
        source = "import importlib\ndef f():\n    importlib.import_module('player')\n    __import__('music')\n"
        self.assertEqual(self.targets("a.py", source), [(3, "player"), (4, "music")])
        self.assertEqual(self.targets("rules/vocal.py", "import importlib\nimportlib.import_module('.titles')\n"),
                         [(2, "rules.titles")])

    def test_standard_library_and_third_party_are_left_out(self):
        self.assertEqual(self.targets("a.py", "import os, numpy\nfrom http import client\nimport musical\n"), [])

    def test_file_imports_skip_a_file_importing_itself(self):
        sources = {"rules/__init__.py": "from . import titles\nimport rules\n", "rules/titles.py": "import rules\n"}
        self.assertEqual(file_imports(sources),
                         [("rules/__init__.py", 1, "rules/titles.py"), ("rules/titles.py", 1, "rules/__init__.py")])


class TestBoundariesOnMadeUpMaps(unittest.TestCase):
    HOME = {"keys.py": "keys", "volume.py": "volume", "volume_events.py": "volume", "core.py": "core"}
    ALLOWED = {"keys": {"core"}, "volume": {"core"}, "core": {"keys", "volume"}}

    def test_imports_inside_a_module_are_not_crossings(self):
        found = crossings([("volume_events.py", 3, "volume.py"), ("keys.py", 9, "volume.py")], self.HOME)
        self.assertEqual(found, {("keys", "volume"): [("keys.py", 9, "volume.py")]})

    def test_a_new_crossing_fails_with_the_file_and_line(self):
        found = crossings([("keys.py", 9, "volume.py"), ("keys.py", 12, "volume_events.py")], self.HOME)
        [problem] = boundary_problems(found, self.ALLOWED, set())
        self.assertIn("Module keys imports module volume", problem)
        self.assertIn("keys.py:9 imports volume.py", problem)
        self.assertIn("keys.py:12 imports volume_events.py", problem)
        self.assertIn("ALLOWED['keys']", problem)
        self.assertIn(MAP, problem)

    def test_an_allowed_or_known_crossing_passes(self):
        found = crossings([("keys.py", 9, "core.py"), ("core.py", 1, "volume.py")], self.HOME)
        self.assertEqual(boundary_problems(found, self.ALLOWED, set()), [])
        found = crossings([("keys.py", 9, "volume.py")], self.HOME)
        self.assertEqual(boundary_problems(found, self.ALLOWED, {("keys", "volume")}), [])

    def test_a_known_crossing_that_is_gone_must_be_deleted(self):
        [problem] = boundary_problems({}, self.ALLOWED, {("keys", "volume")})
        self.assertIn("the crossing is gone", problem)
        self.assertIn("delete it from KNOWN_CROSSINGS", problem)

    def test_a_known_crossing_that_is_allowed_is_redundant(self):
        found = crossings([("keys.py", 9, "core.py")], self.HOME)
        [problem] = boundary_problems(found, self.ALLOWED, {("keys", "core")})
        self.assertIn("an allowed link is not a crossing", problem)

    def test_the_map_names_every_file_and_only_modules(self):
        modules = {"keys": "", "volume": "", "core": "", "tools": ""}
        allowed = dict(self.ALLOWED, tools={"core"})
        self.assertEqual(map_problems(sorted(self.HOME), modules, self.HOME, {}, allowed, set()), [])
        problems = map_problems(["keys.py", "new.py"], modules, {"keys.py": "keys", "gone.py": "volume",
                                                                 "odd.py": "sound"},
                                {"keys.py": ("keys", "shell"), "lost.py": ("core",)},
                                dict(allowed, core={"tools", "keys"}), {("keys", "sound")})
        text = "\n".join(problems)
        self.assertIn("new.py is a production Python file without a module", text)
        self.assertIn("add it to HOME in " + MAP, text)
        self.assertIn("lists gone.py, which is not a tracked production Python file", text)
        self.assertIn("HOME['odd.py'] in " + MAP + " is 'sound'", text)
        self.assertIn("MIXED['keys.py'] in " + MAP + " names 'shell'", text)
        self.assertIn("names its own HOME module 'keys'", text)
        self.assertIn("MIXED in " + MAP + " lists lost.py", text)
        self.assertIn("ALLOWED['core'] in " + MAP + " allows 'tools'", text)
        self.assertIn("('keys', 'sound'): 'sound' is not a key of MODULES", text)
        self.assertEqual(len(map_problems([], modules, {}, {}, {"keys": set()}, set())), 3)   # no rows for 3 modules

    def test_production_files_leave_out_tests_dev_experiments_and_ci(self):
        names = ["music.py", "tests/repo/x.py", "dev/fork_check.py", "experiments/a/b.py", ".github/scripts/c.py",
                 "player.html", "sources/feeds.py"]
        self.assertEqual(production_files(names), ["music.py", "sources/feeds.py"])


class TestUiOnMadeUpBlocks(unittest.TestCase):
    def test_worker_paths_in_strings_count_and_comments_do_not(self):
        source = ("// reads /api/next\n/* and /api/old */\nconst a=await host.api('/api/stats?fresh=1');\n"
                  "fetch(\"/api/drive-login\",{method:'POST'});\nconst u=`/api/media?q=${q}`;\n"
                  "new EventSource('/api/events'); navigator.sendBeacon('/api/bye');\n")
        self.assertEqual(api_paths(source), {"/api/stats": [3], "/api/drive-login": [4], "/api/media": [5],
                                             "/api/events": [6], "/api/bye": [6]})

    def test_regular_expressions_and_division_do_not_confuse_the_reader(self):
        source = ("const id=/^[A-Za-z0-9_'\"-]{11}$/;\nconst half=a/2/b;\nconst w=s.split(/\\s+/)[0];\n"
                  "const x=`a${b?'`':\"}\"}c${'/api/one'}`;\nreturn /'/.test(y)?'/api/two':'';\n")
        self.assertEqual(api_paths(source), {"/api/one": [4], "/api/two": [5]})

    def test_a_url_with_the_path_inside_counts_and_a_lookalike_does_not(self):
        self.assertEqual(api_paths("x('http://127.0.0.1:8791/api/x');y('/apikey');z('/api')\n"),
                         {"/api/x": [1], "/api": [1]})

    def test_a_new_path_fails_and_a_gone_one_must_be_deleted(self):
        found = {"ui/a.js": {"/api/stats": [3], "/api/new-thing": [7, 9]}, "ui/b.js": {}}
        known = {"ui/a.js": {"/api/stats", "/api/old"}}
        problems = ui_problems(found, known)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("ui/a.js:7, ui/a.js:9 references the worker path /api/new-thing", problems[0])
        self.assertIn("BLOCK_HOSTS", problems[0])
        self.assertIn("UI_KNOWN_CALLS['ui/a.js']", problems[0])
        self.assertIn("lists /api/old", problems[1])
        self.assertIn("the call is gone", problems[1])

    def test_a_new_block_needs_an_entry_only_when_it_calls_the_worker(self):
        self.assertEqual(ui_problems({"ui/new.js": {}}, {}), [])
        [problem] = ui_problems({"ui/new.js": {"/api/x": [1]}}, {})
        self.assertIn("UI_KNOWN_CALLS['ui/new.js']", problem)
        problems = ui_problems({"ui/a.js": {}}, {"ui/a.js": set(), "ui/gone.js": {"/api/x"}})
        self.assertTrue(any("is empty: delete the entry" in p for p in problems), problems)
        self.assertTrue(any("ui/gone.js, which is not a tracked ui/*.js file" in p for p in problems), problems)


class TestEventsOnMadeUpSources(unittest.TestCase):
    EVENTS = {"Local\\ADHDPlayerPeek", "Local\\ADHDPlayerUnpeek"}

    def test_each_language_s_spelling_decodes_to_the_same_name(self):
        python = 'a = "Local\\\\ADHDPlayerPeek"\nb = r"Local\\ADHDPlayerUnpeek"\n'
        self.assertTrue(self.EVENTS <= python_strings(python))
        csharp = ('var p = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\\ADHDPlayerPeek");\n'
                  'var u = new EventWaitHandle(false, EventResetMode.AutoReset, "Local\\\\ADHDPlayerUnpeek");\n'
                  'var q = @"say ""hi""";\n')
        self.assertEqual(csharp_waited_events(csharp), self.EVENTS)
        self.assertIn('say "hi"', csharp_strings(csharp))

    def test_a_name_missing_on_either_side_fails(self):
        problems = event_problems({"Local\\ADHDPlayerPeek"}, {"Local\\ADHDPlayerPeek"}, [], self.EVENTS)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("no longer names the event Local\\ADHDPlayerUnpeek", problems[0])
        self.assertIn("waits on the event Local\\ADHDPlayerUnpeek", problems[1])
        self.assertEqual(event_problems(self.EVENTS, self.EVENTS, [], self.EVENTS), [])

    def test_a_new_shared_kernel_object_is_a_new_link(self):
        keys = self.EVENTS | {"Local\\ADHDPlayerKeys", "Local\\ADHDPlayerVolume"}
        exe = ["Local\\ADHDPlayerVolume", *self.EVENTS]
        [problem] = event_problems(keys, self.EVENTS, exe, self.EVENTS)
        self.assertIn("kernel object Local\\ADHDPlayerVolume", problem)
        self.assertIn("bypasses core", problem)


# ---- the checks on the repository -------------------------------------------------------------------------------

class TestModuleBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracked = tracked()
        cls.production = production_files(cls.tracked)

    def fail_with(self, problems):
        if problems:
            self.fail("\n\n" + "\n\n".join(problems))

    def test_every_production_file_has_a_module(self):
        self.fail_with(map_problems(self.production, module_map.MODULES, module_map.HOME, module_map.MIXED,
                                    module_map.ALLOWED, module_map.KNOWN_CROSSINGS))

    def test_modules_import_only_what_the_map_allows(self):
        edges = file_imports({path: read(path) for path in self.production})
        found = crossings(edges, module_map.HOME)
        self.fail_with(boundary_problems(found, module_map.ALLOWED, module_map.KNOWN_CROSSINGS))

    def test_ui_blocks_call_no_new_worker_paths(self):
        blocks = [name for name in self.tracked if name.startswith("ui/") and name.endswith(".js")]
        self.assertTrue(blocks, "no ui/*.js file found: has the folder moved?")
        self.fail_with(ui_problems({name: api_paths(read(name)) for name in blocks}, module_map.UI_KNOWN_CALLS))

    def test_the_keys_reach_the_exe_only_through_the_named_events(self):
        sources = [name for name in self.tracked if name.startswith(EXE) and name.endswith(".cs")]
        self.assertTrue(sources, f"no C# source found in {EXE}: has the exe moved?")
        exe_strings = [text for name in sources for text in csharp_strings(read(name))]
        exe_waits = set().union(*(csharp_waited_events(read(name)) for name in sources))
        self.fail_with(event_problems(python_strings(read(KEYS)), exe_waits, exe_strings,
                                      module_map.KEYS_TO_SHELL_EVENTS))


if __name__ == "__main__":
    unittest.main()
