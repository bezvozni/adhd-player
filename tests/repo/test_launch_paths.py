"""Files that the exe, the autostart and the worker's restart helpers start by path stay at that path (#333).

An installed ADHDPlayer.exe (desktop/windows/exe/*.cs) is compiled once and is not updated together with the Python
code when its self-update is off; the Task Scheduler entry that install-startup.ps1 registered keeps a full path; and a
running worker that has just applied an update restarts itself from its old code in memory. All of them start player
files by path. If such a file moves while the player is split into modules, the player stops on the listener's PC.

So this test reads, from the source text and without importing any Windows-only code, the repository paths these
launchers start or read, and fails when one of them is not a tracked file. Three parts:

  1. every path a launcher names is tracked (test_every_launch_path_is_tracked);
  2. the extractor still finds what each launcher starts today (REQUIRED), so a rewritten launcher that the extractor
     no longer understands fails here instead of passing with nothing to check (test_the_extractor_still_finds_...);
     the same test fails on a source-file literal in a C# source that the extractor cannot place (a Path.Combine
     chain over a base it does not know), since nothing would check that file;
  3. FROZEN files stay tracked at their path whatever today's sources say, because exes and processes already
     running in the field start or import them by that path (FROZEN says which, file by file).

The extractors are pure functions over text and are tested with small synthetic inputs first.
"""

import ast
import posixpath
import re
import subprocess
import unittest

from tests.paths import ROOT

# ---- what is checked -------------------------------------------------------------------------------------------------

# Launchers besides every tracked desktop/windows/exe/*.cs. desktop/portable.py starts only Chrome with a runtime
# profile folder today (no player file), and it is read so that a future launch from there is checked too.
LAUNCHERS = (
    "desktop/windows/install-startup.ps1",   # Task Scheduler entry: <root>\music.py ensure-worker
    "updates.py",                            # restart_worker and _restart_main: updates.py restart, music.py
    "worker.py",                             # start(): music.py worker
    "desktop/windows/__init__.py",           # KEYS_SCRIPT: hotkeys/keys.py; volume.py beside it
    "desktop/portable.py",
)

# What the extractor must find in each launcher today. When a launcher is rewritten and the extractor stops
# finding one of these, test_the_extractor_still_finds_what_each_launcher_starts fails instead of this test passing
# with nothing to check. AdminKeys.cs, Accounts.cs, Download.cs, Frame.cs, GitHubLogin.cs, Migrate.cs, Payload.cs and
# SelfUpdate.cs have no entry: they name only runtime data (state\, cache\, markers) or folders outside the player
# folder (Program Files, the exe's own folder).
REQUIRED = {
    "desktop/windows/exe/Shell.cs": {"music.py", "desktop/windows/hotkeys/keys.py"},
    "desktop/windows/exe/Runtime.cs": {"desktop/windows/runtime_packages.py", "desktop/windows/runtime-lock.json"},
    "desktop/windows/install-startup.ps1": {"music.py"},
    "updates.py": {"music.py", "updates.py"},
    "worker.py": {"music.py"},
    "desktop/windows/__init__.py": {"desktop/windows/hotkeys/keys.py"},
}

# Files that stay tracked at this path whatever the current sources say: something already installed or already
# running starts or imports them by this path. Each value says what, and frozen_message prints it as the reason, so
# keep every value true for its own file.
FROZEN = {
    "music.py": "the exe starts <root>\\music.py ensure-worker (Shell.cs EnsureWorker) and finds a running worker "
                "by it in the process command line (FindWorkerProcess); the Task Scheduler entry from "
                "install-startup.ps1 stores its full path",
    "updates.py": "a worker that has just applied an update starts <root>/updates.py restart from its old code still "
                  "in memory (updates.py restart_worker), so the very update that moves it would leave the worker "
                  "stopped",
    "desktop/windows/hotkeys/keys.py": "the exe starts it (Shell.cs EnsureHotkeys) and stops another folder's copy by "
                                       "this path in its command line (Shell.cs StopForeign)",
    # Not started by path by an exe itself: keys.py, which exes start by path, imports it as desktop.windows.volume
    # after putting the player folder on sys.path; desktop/windows/__init__.py reads volume.py beside itself to restart
    # stale keys; exe-live.yml imports desktop.windows.volume in the unpacked player folder. Pinned with the others by
    # #333 so that the module split leaves the keys' import alone.
    "desktop/windows/volume.py": "keys.py, which installed exes start by path, imports it as desktop.windows.volume",
    "desktop/windows/runtime_packages.py": "the exe runs it with its own Python to install the packages "
                                           "(Runtime.cs Packages: Source = <root>\\desktop\\windows)",
    "desktop/windows/runtime-lock.json": "the exe reads it to download and check its Python and passes it to "
                                         "runtime_packages.py (Runtime.cs LockFile)",
}

# Runtime data, not sources: the folders updates.py never writes (KEEP) and files the exe or the worker write.
RUNTIME_FOLDERS = ("state", "cache", "runtime", "auth", "browser", "library", "webview", "models")
RUNTIME_FILES = {
    "window.txt", "github-token.txt", "github-client-id.txt", "version.txt", "cookies.json", "shell.log", "task.xml",
    "payload-id.txt",
}

THIS = "tests/repo/test_launch_paths.py"
SECTION = "AGENTS.md section 4, \"A merge to main reaches the owner's live player\""


# ---- shared path helpers ---------------------------------------------------------------------------------------------

def _norm(path):
    """A repository-relative posix path; "" is the repository root, "../x" lies outside it."""
    path = posixpath.normpath(path) if path else ""
    return "" if path == "." else path


def _join(base, *parts):
    pieces = [base] + [part.replace("\\", "/") for part in parts]
    return _norm("/".join(piece.strip("/") for piece in pieces if piece.strip("/")))


def _parent(path):
    return _norm(path + "/..") if path else ".."


def is_runtime_data(path):
    """True for files the player writes at run time; the launchers name them, but no source lives there.

    A name that starts with a dot is a marker or a checkout's own folder (.payload-id, .source-sha, .runtime-lock,
    .git), not a source a launcher starts."""
    parts = path.split("/")
    name = parts[-1]
    return parts[0] in RUNTIME_FOLDERS or name in RUNTIME_FILES or name.startswith(".")


def outside_repository(path):
    return path == ".." or path.startswith("../")


# ---- C# (desktop/windows/exe/*.cs) -----------------------------------------------------------------------------------

# Names that stand for the player folder: Program.Root (Shell.cs), and the root parameters of StopForeign,
# Migrate.HasData and Download.PartPath. A property or local set to a Path.Combine chain over one of these (Runtime.cs
# Source = Root\desktop\windows) becomes a name for that folder too.
CS_ROOTS = {"Root", "Program.Root", "root"}

# Source-file literals that csharp_unplaced reports but that name no player source, as {(file, literal): reason}: for
# a file outside the player folder (Program Files, the exe's own folder) that the extractor cannot tell apart from one
# inside it. Empty today: every source-file literal in the exe sources sits in a chain over CS_ROOTS. An entry that
# no longer matches anything fails the test, so the list only shrinks with the code it explains.
CS_UNPLACED_KNOWN = {}

_CS_TOKEN = re.compile(r'''
      (?P<space>\s+)
    | (?P<comment>//[^\n]*|/\*.*?\*/)
    | (?P<opaque>\$@"(?:[^"]|"")*"|@\$"(?:[^"]|"")*"|\$"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)+')
    | (?P<verbatim>@"(?:[^"]|"")*")
    | (?P<string>"(?:[^"\\\n]|\\.)*")
    | (?P<name>@?[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)
    | (?P<other>.)
''', re.S | re.X)
_CS_ESCAPES = {"\\": "\\", '"': '"', "'": "'", "n": "\n", "t": "\t", "r": "\r", "0": "\0"}
_SOURCE_EXTENSION = r"\.(?:py|pyw|json|ps1|cmd|bat|html|js)"
# A string literal that is a relative path to a source file, such as @"desktop\windows\hotkeys\keys.py".
_SOURCE_LITERAL = re.compile(r"(?:[\w.-]+[\\/])+[\w.-]+" + _SOURCE_EXTENSION)
# A string literal shaped like a file name or a path that ends in a source file: "music.py", @"..\x.py", "\\keys.py".
# A message that only mentions a file ("runtime_packages.py exited with ") has spaces and is not one.
_SOURCE_FILE = re.compile(r"[^\s\"'<>|*?]*" + _SOURCE_EXTENSION)


def _cs_tokens(text):
    """([(kind, value)], [offset in text]) for every token but spaces and comments."""
    tokens, offsets = [], []
    for match in _CS_TOKEN.finditer(text):
        kind, value = match.lastgroup, match.group()
        if kind in ("space", "comment"):
            continue
        offsets.append(match.start())
        if kind == "verbatim":
            tokens.append(("str", value[2:-1].replace('""', '"')))
        elif kind == "string":
            tokens.append(("str", re.sub(r"\\(.)", lambda m: _CS_ESCAPES.get(m.group(1), m.group()), value[1:-1])))
        elif kind == "name":
            tokens.append(("name", re.sub(r"\s+", "", value).lstrip("@")))
        else:
            tokens.append(("other", value))
    return tokens, offsets


class _CsParse:
    """Every Path.Combine call of one file, parsed into ("call", [args], start) nodes; a single-token argument is
    ("str" or "name", value, token index)."""

    def __init__(self, tokens):
        self.tokens, self.calls, self.consumed = tokens, [], set()
        self.scan(0, len(tokens))

    def is_combine(self, at):
        kind, value = self.tokens[at]
        return (kind == "name" and (value == "Path.Combine" or value.endswith(".Path.Combine"))
                and at + 1 < len(self.tokens) and self.tokens[at + 1] == ("other", "("))

    def scan(self, start, end):
        at = start
        while at < end:
            if self.is_combine(at):
                call, at = self.call(at)
                self.calls.append(call)
            else:
                at += 1

    def call(self, at):
        args, i = [], at + 2
        while True:
            begin, depth = i, 0
            while i < len(self.tokens):
                kind, value = self.tokens[i]
                if kind == "other" and value in "([{":
                    depth += 1
                elif kind == "other" and value in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                elif kind == "other" and value == "," and depth == 0:
                    break
                i += 1
            args.append(self.argument(begin, i))
            if i >= len(self.tokens) or self.tokens[i] == ("other", ")"):
                return ("call", args, at), i + 1
            i += 1

    def argument(self, begin, end):
        if end - begin == 1 and self.tokens[begin][0] in ("str", "name"):
            if self.tokens[begin][0] == "str":
                self.consumed.add(begin)
            return self.tokens[begin] + (begin,)
        if end - begin > 1 and self.is_combine(begin):
            call, after = self.call(begin)
            if after == end:
                return call
            self.calls.append(call)       # Path.Combine(...) + ".bak": still a path of its own
            self.scan(after, end)
            return ("other", None)
        self.scan(begin, end)             # a call that wraps a path, such as Path.GetFullPath(Path.Combine(...))
        return ("other", None)

    def alias(self, call):
        """The property or variable a call is assigned to: X { get { return <call>; } } or X = <call>."""
        at, tokens = call[2], self.tokens
        before = [tokens[at - n] if at - n >= 0 else ("", "") for n in range(1, 6)]
        if before[0] == ("other", "=") and before[1][0] == "name":
            return before[1][1]
        if (before[0] == ("name", "return") and before[1] == ("other", "{") and before[2] == ("name", "get")
                and before[3] == ("other", "{") and before[4][0] == "name"):
            return before[4][1]
        return None


def _cs_value(node, aliases):
    if node[0] == "name":
        return "" if node[1] in CS_ROOTS else aliases.get(node[1])
    if node[0] != "call" or not node[1]:
        return None
    base = _cs_value(node[1][0], aliases)
    if base is None or any(arg[0] != "str" for arg in node[1][1:]):
        return None
    return _join(base, *(arg[1] for arg in node[1][1:]))


def _cs_literals(node):
    """[(literal, token index)] for every string literal of a parsed Path.Combine chain, in order."""
    if node[0] == "str":
        return [(node[1], node[2])]
    if node[0] == "call":
        return [found for arg in node[1] for found in _cs_literals(arg)]
    return []


def _names_runtime_data(literals, name):
    """True when the literals of one path put the file `name` in a runtime folder, or name a runtime file."""
    parts = [part for literal in literals for part in re.split(r"[\\/]", literal)]
    return any(part in RUNTIME_FOLDERS for part in parts) or name in RUNTIME_FILES or name.startswith(".")


def _cs_analyse(text):
    """(paths, unplaced) of one C# source: the repository paths it names, and [(line, literal)] for every literal that
    names a source file somewhere the extractor cannot place: in a Path.Combine chain whose base is not the player
    folder as far as it knows, or alone without the form of a path inside the player folder."""
    tokens, offsets = _cs_tokens(text)
    parse = _CsParse(tokens)
    named = [(parse.alias(call), call) for call in parse.calls]
    aliases = {}
    for _ in range(10):                   # a property may use one defined below it
        values = {}
        for name, call in named:
            value = _cs_value(call, aliases)
            if name and name not in CS_ROOTS and value is not None:
                values.setdefault(name, set()).add(value)
        resolved = {name: next(iter(found)) for name, found in values.items() if len(found) == 1}
        if resolved == aliases:
            break
        aliases = resolved

    def line(index):
        return text.count("\n", 0, offsets[index]) + 1

    paths, unplaced = set(), set()
    for call in parse.calls:
        value = _cs_value(call, aliases)
        if value is not None:
            paths.add(value)
            continue
        literals = _cs_literals(call)
        for literal, index in literals:
            name = re.split(r"[\\/]", literal)[-1]
            if _SOURCE_FILE.fullmatch(literal) and not _names_runtime_data([lit for lit, _ in literals], name):
                unplaced.add((line(index), literal))
    for index, (kind, value) in enumerate(tokens):
        if kind != "str" or index in parse.consumed or not _SOURCE_FILE.fullmatch(value):
            continue
        path = _join("", value) if _SOURCE_LITERAL.fullmatch(value) else None
        if path is not None and not outside_repository(path):
            paths.add(path)
        elif not _names_runtime_data([value], re.split(r"[\\/]", value)[-1]):
            unplaced.add((line(index), value))
    return {path for path in paths if path}, sorted(unplaced)


def csharp_launch_paths(text):
    """Repository paths a C# source names: Path.Combine chains over the player folder, and source-file literals."""
    return _cs_analyse(text)[0]


def csharp_unplaced(text):
    """[(line, literal)]: source-file literals of a C# source that csharp_launch_paths cannot place, so cannot check."""
    return _cs_analyse(text)[1]


# ---- PowerShell (install-startup.ps1) --------------------------------------------------------------------------------

_PS_JOIN = re.compile(r"""Join-Path\s+(?:-Path\s+)?\$(?P<var>\w+)\s+(?:-ChildPath\s+)?"""
                      r"""(?P<q>['"])(?P<child>[^'"\r\n]*)(?P=q)""", re.I)
_PS_ASSIGN = re.compile(r"^\s*\$(?P<var>\w+)\s*=", re.I)


def powershell_launch_paths(text, path):
    """Repository paths a PowerShell script builds with Join-Path from $PSScriptRoot or a variable set from it."""
    env, found = {"psscriptroot": _parent(path)}, set()
    for line in re.sub(r"<#.*?#>", "", text, flags=re.S).splitlines():
        if line.lstrip().startswith("#"):
            continue
        values = []
        for match in _PS_JOIN.finditer(line):
            base = env.get(match["var"].lower())
            values.append(None if base is None else _join(base, match["child"]))
        found.update(value for value in values if value)
        assign = _PS_ASSIGN.match(line)
        if assign:
            resolved = [value for value in values if value is not None]
            if resolved:
                env[assign["var"].lower()] = resolved[0]
            else:
                env.pop(assign["var"].lower(), None)
    return found


# ---- Python (updates.py, worker.py, desktop/windows/__init__.py, desktop/portable.py) --------------------------------

_PASS_THROUGH = {"Path", "pathlib.Path", "PurePath", "pathlib.PurePath", "os.path.abspath", "os.path.realpath",
                 "os.path.normpath", "os.fspath", "str"}


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return base and base + "." + node.attr
    return None


def _text(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _base_of(node):
    """The sub-expression a path expression extends (root in root / "x"), or None."""
    if isinstance(node, ast.BinOp):
        return node.left
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("with_name", "joinpath"):
            return node.func.value
        if _dotted(node.func) == "os.path.join" and node.args:
            return node.args[0]
    return None


class _PyPaths:
    """Evaluates path expressions of one module: Path(__file__).resolve().parent, X.parents[n], X / "a",
    os.path.join(X, "a"), X.with_name("a"), module.HERE of an imported root module, and function defaults."""

    def __init__(self, path, modules):
        self.path, self.modules, self.found, self.module_envs = path, modules or {}, set(), {}

    def module_env(self, alias):
        """The names a root module binds to paths; it may itself read another root module's (music.HERE is
        player_paths.HERE), so its own imports resolve through the same map."""
        if alias not in self.module_envs:
            path, text = self.modules[alias]
            self.module_envs[alias] = {}                  # a module that imports itself back finds nothing
            inner = _PyPaths(path, self.modules)
            inner.module_envs = self.module_envs
            self.module_envs[alias] = inner.block(ast.parse(text).body, {})
        return self.module_envs[alias]

    def value(self, node, env):
        """(path, constructed): constructed when the path was built from a literal here, not just named."""
        if isinstance(node, ast.Name):
            return (self.path if node.id == "__file__" else env.get(node.id)), False
        if isinstance(node, ast.Attribute):
            if node.attr == "parent":
                base, _ = self.value(node.value, env)
                return (None if base is None else _parent(base)), False
            if isinstance(node.value, ast.Name) and node.value.id in self.modules:
                return self.module_env(node.value.id).get(node.attr), False
            return None, False
        if isinstance(node, ast.Subscript):
            if (isinstance(node.value, ast.Attribute) and node.value.attr == "parents"
                    and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)):
                base, _ = self.value(node.value.value, env)
                if base is None:
                    return None, False
                for _ in range(node.slice.value + 1):
                    base = _parent(base)
                return base, False
            return None, False
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            base, _ = self.value(node.left, env)
            return (None, False) if base is None or not _text(node.right) else (_join(base, node.right.value), True)
        if isinstance(node, ast.Call):
            name, args = _dotted(node.func), node.args
            if name in _PASS_THROUGH and len(args) == 1 and not node.keywords:
                return self.value(args[0], env)
            if name == "os.path.dirname" and len(args) == 1:
                base, _ = self.value(args[0], env)
                return (None if base is None else _parent(base)), False
            if name == "os.path.join" and len(args) > 1:
                base, _ = self.value(args[0], env)
                if base is None or not all(_text(arg) for arg in args[1:]):
                    return None, False
                return _join(base, *(arg.value for arg in args[1:])), True
            if isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in ("resolve", "absolute") and not args:
                    return self.value(node.func.value, env)
                if attr in ("with_name", "joinpath") and args and all(_text(arg) for arg in args):
                    base, _ = self.value(node.func.value, env)
                    if base is None or (attr == "with_name" and len(args) != 1):
                        return None, False
                    start = _parent(base) if attr == "with_name" else base
                    return _join(start, *(arg.value for arg in args)), True
        return None, False

    def report(self, expr, env):
        values = {}
        for node in ast.walk(expr):
            path, constructed = self.value(node, env)
            if constructed and path is not None:
                values[node] = path
        bases = {_base_of(node) for node in values}
        self.found.update(path for node, path in values.items() if node not in bases)

    def block(self, statements, env):
        """Walk statements in order; returns the names bound to paths at the end."""
        for statement in statements:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.function(statement, env)
                continue
            if isinstance(statement, ast.ClassDef):
                self.block(statement.body, dict(env))
                continue
            children = []
            for field, value in ast.iter_fields(statement):
                items = value if isinstance(value, list) else [value]
                for item in items:
                    if isinstance(item, ast.expr):
                        self.report(item, env)
                    elif isinstance(item, ast.withitem):
                        self.report(item.context_expr, env)
                    elif isinstance(item, (ast.excepthandler, ast.match_case)):
                        children.append(item.body)
                if field in ("body", "orelse", "finalbody") and isinstance(value, list):
                    children.append(value)
            targets = statement.targets if isinstance(statement, ast.Assign) else (
                [statement.target] if isinstance(statement, ast.AnnAssign) and statement.value is not None else [])
            if len(targets) == 1 and isinstance(targets[0], ast.Name):
                path, _ = self.value(statement.value, env)
                if path is None:
                    env.pop(targets[0].id, None)
                else:
                    env[targets[0].id] = path
            for child in children:
                self.block(child, env)
        return env

    def function(self, node, env):
        inner, arguments = dict(env), node.args
        positional = arguments.posonlyargs + arguments.args
        defaults = [None] * (len(positional) - len(arguments.defaults)) + list(arguments.defaults)
        pairs = list(zip(positional, defaults)) + list(zip(arguments.kwonlyargs, arguments.kw_defaults))
        for argument in [arguments.vararg, arguments.kwarg]:
            if argument is not None:
                pairs.append((argument, None))
        for argument, default in pairs:
            path = None
            if default is not None:
                self.report(default, env)
                path, _ = self.value(default, env)
            if path is None:
                inner.pop(argument.arg, None)
            else:
                inner[argument.arg] = path
        self.block(node.body, inner)


def python_launch_paths(text, path, modules=None):
    """Repository paths a Python module builds from its own location, by reading its source.

    modules maps an imported name to (repository path, source) of a root module, so music.HERE resolves."""
    paths = _PyPaths(path, modules)
    paths.block(ast.parse(text).body, {})
    return {found for found in paths.found if found}


# ---- the checks ------------------------------------------------------------------------------------------------------

def launch_paths(path, text, modules=None):
    """The source files a launcher at `path` starts or reads, runtime data and paths outside the repository left out."""
    if path.endswith(".cs"):
        raw = csharp_launch_paths(text)
    elif path.endswith(".ps1"):
        raw = powershell_launch_paths(text, path)
    elif path.endswith(".py"):
        raw = python_launch_paths(text, path, modules)
    else:
        raise ValueError(f"no extractor for {path}: add one to {THIS}")
    return {found for found in raw if found and not outside_repository(found) and not is_runtime_data(found)}


def present(path, tracked):
    """A tracked file, or a folder that holds tracked files (Runtime.cs Source is desktop\\windows)."""
    return path in tracked or any(name.startswith(path + "/") for name in tracked)


def missing_launch_paths(found, tracked):
    """[(launcher, path)] for every path a launcher names that no tracked file answers."""
    return sorted((launcher, path) for launcher, paths in found.items() for path in paths if not present(path, tracked))


def parser_rot(found, required):
    """[(launcher, path)] for every REQUIRED path the extractor no longer finds in its launcher."""
    return sorted((launcher, path) for launcher, paths in required.items()
                  for path in paths if path not in found.get(launcher, set()))


def unplaced_sources(unplaced, known):
    """([(launcher, line, literal)] that no entry of known explains, [(launcher, literal)] entries of known that
    explain nothing any more); unplaced is {launcher: csharp_unplaced(its text)}."""
    new = sorted((launcher, line, literal) for launcher, found in unplaced.items() for line, literal in found
                 if (launcher, literal) not in known)
    seen = {(launcher, literal) for launcher, found in unplaced.items() for _, literal in found}
    return new, sorted(set(known) - seen)


def missing_frozen(frozen, tracked):
    return sorted(path for path in frozen if path not in tracked)


def missing_message(missing):
    lines = [f"  {launcher} starts or reads {path!r} by path, but no tracked file is there"
             for launcher, path in missing]
    return ("\n".join(lines) + "\nEither the file moved: put it back, or change the launcher in the same commit "
            "(for a file in FROZEN, also leave a stub at the old path and, where an installed exe starts or reads "
            "it, release an exe first, " + SECTION + "; FROZEN says which); "
            "or the launcher changed and the extractor misreads it: fix csharp_launch_paths, powershell_launch_paths "
            f"or python_launch_paths in {THIS}. Runtime data that is not a source goes into RUNTIME_FOLDERS or "
            "RUNTIME_FILES there.")


def rot_message(rot):
    lines = [f"  {launcher}: the extractor no longer finds {path!r}" for launcher, path in rot]
    return ("\n".join(lines) + f"\nThese launchers started these files by path when REQUIRED in {THIS} was written. "
            "If a launcher's code was rewritten, update csharp_launch_paths, powershell_launch_paths or "
            "python_launch_paths there so it reads the new form; only if the launcher really stopped starting the "
            "file, or now starts it at another path, change REQUIRED (and keep a file in FROZEN where it is). A "
            "launcher that is no longer tracked, or a root module a launcher imports that moved (worker.py reads "
            "music.HERE from music.py), shows here too: fix the other failures of this file first.")


def unplaced_message(new, stale):
    lines = [f"  {launcher} line {line}: {literal!r} names a source file, but the extractor cannot tell which folder "
             "it is in, so nothing checks that the file exists" for launcher, line, literal in new]
    lines += [f"  CS_UNPLACED_KNOWN lists {literal!r} in {launcher}, which no longer has it: remove the entry"
              for launcher, literal in stale]
    return ("\n".join(lines) + f"\nFor each unplaced literal above, in {THIS}: if its Path.Combine chain starts from "
            "the player folder under a base the extractor does not know (such as Path.Combine(Program.Home, "
            "\"player\")), teach csharp_launch_paths that base (a plain name goes into CS_ROOTS, another form into "
            "_cs_value), or build the chain from Root in the exe source; if it is runtime data, add its folder or file "
            "name to RUNTIME_FOLDERS or RUNTIME_FILES; if it lies outside the player folder, add (file, literal) to "
            "CS_UNPLACED_KNOWN with the reason.")


def frozen_message(missing, frozen):
    lines = [f"  {path} is no longer tracked at this path, but {frozen[path]}" for path in missing]
    return ("\n".join(lines) + "\nMoving such a file needs a stub left at the old path and, where an installed "
            "exe starts or reads it, an exe release first (" + SECTION + "); FROZEN in " + THIS + " records why each "
            "file is pinned.")


# ---- the real repository ---------------------------------------------------------------------------------------------

def tracked_files():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return {name for name in out.decode("utf-8").split("\0") if name}


def launchers(tracked):
    exe = sorted(name for name in tracked if re.fullmatch(r"desktop/windows/exe/[^/]+\.cs", name))
    return exe + list(LAUNCHERS)


def imported_root_modules(text, tracked):
    """{name: (path, source)} for the repository's root modules a launcher imports, and the root modules those import
    in turn (worker.py: music, which takes HERE from player_paths)."""
    modules, todo = {}, [text]
    while todo:
        for node in ast.walk(ast.parse(todo.pop())):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    path = alias.name + ".py"
                    name = alias.asname or alias.name
                    if "." not in alias.name and path in tracked and name not in modules:
                        modules[name] = (path, (ROOT / path).read_text(encoding="utf-8-sig"))
                        todo.append(modules[name][1])
    return modules


def repository_unplaced(tracked):
    return {name: csharp_unplaced((ROOT / name).read_text(encoding="utf-8-sig"))
            for name in launchers(tracked) if name.endswith(".cs") and name in tracked}


def repository_launch_paths(tracked):
    found = {}
    for name in launchers(tracked):
        if name not in tracked:
            continue                      # test_every_launcher_is_tracked names it
        text = (ROOT / name).read_text(encoding="utf-8-sig")
        found[name] = launch_paths(name, text, imported_root_modules(text, tracked) if name.endswith(".py") else None)
    return found


# ---- tests: the extractors on synthetic text -------------------------------------------------------------------------

class TestCSharp(unittest.TestCase):
    def paths(self, text):
        return launch_paths("desktop/windows/exe/Synthetic.cs", text)

    def test_a_chain_over_the_player_folder(self):
        text = 'var s = new ProcessStartInfo(py, "-B \\"" + Path.Combine(Root, "music.py") + "\\"");'
        self.assertEqual(self.paths(text), {"music.py"})
        self.assertEqual(self.paths('string s = Path.Combine(Path.Combine(Path.Combine(Program.Root, "desktop"), '
                                    '"windows"), "volume.py");'),
                         {"desktop/windows/volume.py"})
        self.assertEqual(self.paths('Path.Combine(Program.Root, "desktop", "windows", "volume.py")'),
                         {"desktop/windows/volume.py"})

    def test_a_verbatim_and_an_escaped_string(self):
        self.assertEqual(self.paths(r'string keys = Path.Combine(root, @"desktop\windows\hotkeys\keys.py");'),
                         {"desktop/windows/hotkeys/keys.py"})
        self.assertEqual(self.paths(r'Path.Combine(Root, "desktop\\windows\\volume.py")'),
                         {"desktop/windows/volume.py"})

    def test_a_property_that_names_a_folder(self):
        # As Runtime.cs: LockFile uses Source, which is defined below it here, and is used by a later call.
        text = '''
            static string LockFile { get { return Path.Combine(Source, "runtime-lock.json"); } }
            static string Source { get { return Path.Combine(Path.Combine(Program.Root, "desktop"), "windows"); } }
            void Run() { Start("-B \\"" + Path.Combine(Source, "runtime_packages.py") + "\\" \\"" + LockFile); }
        '''
        self.assertEqual(self.paths(text), {"desktop/windows", "desktop/windows/runtime-lock.json",
                                            "desktop/windows/runtime_packages.py"})

    def test_a_source_literal_outside_path_combine(self):
        self.assertEqual(self.paths(r'const string Keys = @"desktop\windows\hotkeys\keys.py";'),
                         {"desktop/windows/hotkeys/keys.py"})

    def test_what_is_not_a_player_source(self):
        text = r'''
            // Path.Combine(Root, "old.py") in a comment
            /* Path.Combine(Root, "older.py") */
            Path.Combine(Home, "player");
            Path.Combine(Folder, "python.exe");
            Path.Combine(Program.Home, @"player\shell.py");
            Path.Combine(Program.Root, folder);
            Path.Combine(Path.Combine(Program.Root, "state"), "github-token.txt");
            Path.Combine(Path.Combine(root, "cache"), "exe-update.part");
            Path.Combine(Path.Combine(Program.Home, "player"), "window.txt");
            Path.Combine(player, ".payload-id");
            const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
            var m = Regex.Match(line, @"""([A-Za-z]:\\[^""]*?)\\music\.py""\s+(ensure-worker|worker)\b");
            Log("keys: missing " + script + " runtime_packages.py exited");
        '''
        self.assertEqual(self.paths(text), set())
        # Of these, only the .py under a base the extractor does not know is reported as a file it cannot place.
        self.assertEqual(csharp_unplaced(text), [(6, r"player\shell.py")])

    def test_an_ambiguous_name_is_not_a_folder(self):
        text = '''
            void A() { string base = Path.Combine(Root, "one"); }
            void B() { string base = Path.Combine(Root, "two"); Start(Path.Combine(base, "x.py")); }
        '''
        self.assertEqual(self.paths(text), {"one", "two"})
        self.assertEqual(csharp_unplaced(text), [(3, "x.py")])

    def test_a_source_literal_the_extractor_cannot_place(self):
        text = r'''
            string player = Path.Combine(Program.Home, "player");
            Start(Path.Combine(player, "music.py"));
            Start(Path.Combine(Root, name, "keys.py"));
            Start(Path.Combine(GetRoot(),
                               "desktop\\windows\\volume.py"));
            const string Script = "worker.py";
            Start(Path.Combine(Root, "desktop") + @"\keys.py");
            Start(@"..\music.py");
        '''
        self.assertEqual(csharp_unplaced(text), [(3, "music.py"), (4, "keys.py"), (6, r"desktop\windows\volume.py"),
                                                 (7, "worker.py"), (8, r"\keys.py"), (9, r"..\music.py")])
        self.assertEqual(self.paths(text), {"desktop"})

    def test_what_the_unplaced_check_lets_pass(self):
        text = r'''
            Start(Path.Combine(Root, "music.py"));
            string keys = @"desktop\windows\hotkeys\keys.py";
            Path.Combine(Path.Combine(Program.Home, "player"), "state", "drive.json");
            Path.Combine(Program.Home, "cookies.json");
            Path.Combine(player, ".payload.json");
            Path.Combine(Folder, "python.exe");
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "ADHD Player keys");
            Log("runtime_packages.py exited with " + code);
            Tip("put the JSON in player\\state\\drive\\oauth-client.json");
            Regex.Match(line, @"(?:^|\s)([A-Za-z]:\\\S*?)\\music\.py\s+(ensure-worker|worker)\b");
            // Start(Path.Combine(Home, "commented.py"));
        '''
        self.assertEqual(csharp_unplaced(text), [])
        self.assertEqual(self.paths(text), {"music.py", "desktop/windows/hotkeys/keys.py"})

    def test_a_moved_keys_path_is_reported_missing(self):
        # Mutation (b) of #333 as a lasting test: Shell.cs pointing at a keys.py that is not tracked.
        text = r'string script = Path.Combine(Root, @"desktop\windows\keys\keys.py");'
        found = {"desktop/windows/exe/Shell.cs": launch_paths("desktop/windows/exe/Shell.cs", text)}
        tracked = {"desktop/windows/hotkeys/keys.py", "desktop/windows/exe/Shell.cs"}
        self.assertEqual(missing_launch_paths(found, tracked),
                         [("desktop/windows/exe/Shell.cs", "desktop/windows/keys/keys.py")])


class TestPowerShell(unittest.TestCase):
    def test_the_autostart_script(self):
        text = '''
            # Join-Path $root 'commented.py'
            $root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\\..')).Path   # the player checkout
            $player = Join-Path $root 'music.py'
            $pythonw = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
        '''
        self.assertEqual(launch_paths("desktop/windows/install-startup.ps1", text), {"music.py"})

    def test_paths_from_the_script_folder(self):
        text = '$a = Join-Path $PSScriptRoot "volume.py"\n$b = Join-Path -Path $PSScriptRoot -ChildPath \'..\\x.ps1\''
        self.assertEqual(launch_paths("desktop/windows/a.ps1", text), {"desktop/windows/volume.py", "desktop/x.ps1"})

    def test_unknown_or_outside_paths(self):
        text = ("Join-Path $elsewhere 'music.py'\n<#\nJoin-Path $PSScriptRoot 'block.py'\n#>\n"
                "Join-Path $PSScriptRoot '..\\..\\..\\tools'")
        self.assertEqual(launch_paths("desktop/windows/a.ps1", text), set())

    def test_a_variable_set_again_forgets_its_path(self):
        text = "$root = Join-Path $PSScriptRoot '..\\..'\n$root = Get-Location\nJoin-Path $root 'music.py'"
        self.assertEqual(launch_paths("desktop/windows/a.ps1", text), set())


class TestPython(unittest.TestCase):
    def test_a_script_beside_the_package(self):
        text = ('from pathlib import Path\nHERE = Path(__file__).resolve().parent\nROOT = HERE.parents[1]\n'
                'KEYS_SCRIPT = HERE / "hotkeys" / "keys.py"\nTOOLS = ROOT.parents[1] / "tools"\n'
                'def times():\n    return [KEYS_SCRIPT, Path(__file__).with_name("volume.py")]\n'
                'def start():\n    Popen([pythonw(), str(KEYS_SCRIPT)], cwd=str(ROOT / "browser" / "x"))\n')
        self.assertEqual(launch_paths("desktop/windows/__init__.py", text),
                         {"desktop/windows/hotkeys/keys.py", "desktop/windows/volume.py"})

    def test_a_default_argument_is_the_folder(self):
        text = ('import os, sys\nfrom pathlib import Path\nHERE = Path(__file__).resolve().parent\n'
                'def restart_worker(root=HERE):\n    cmd = [sys.executable, str(root / "updates.py"), "restart"]\n'
                'def sync(python=None, root=HERE):\n    lock = root / "desktop" / "windows" / "runtime-lock.json"\n'
                'def apply(root, sha):\n    (root / "elsewhere.py").write_text(sha)\n'
                'def main():\n    Popen([sys.executable, str(HERE / "music.py"), "ensure-worker"], cwd=HERE)\n')
        # Only whole paths: not "desktop" or "desktop/windows" on the way to the lock.
        self.assertEqual(launch_paths("updates.py", text),
                         {"updates.py", "desktop/windows/runtime-lock.json", "music.py"})

    def test_an_imported_root_module(self):
        text = ('import os, sys\nimport music\n'
                'def start():\n    spawn([sys.executable, os.path.join(music.HERE, "music.py"), "worker"])\n')
        music = ("music.py", "import os\nHERE = os.path.dirname(os.path.abspath(__file__))\n")
        self.assertEqual(launch_paths("worker.py", text, {"music": music}), {"music.py"})
        self.assertEqual(launch_paths("worker.py", text), set())
        music = ("music.py", "import player_paths\nHERE = player_paths.HERE\n")
        player_paths = ("player_paths.py", "from pathlib import Path\nROOT = Path(__file__).resolve().parent\n"
                                           "HERE = str(ROOT)\n")
        self.assertEqual(launch_paths("worker.py", text, {"music": music, "player_paths": player_paths}),
                         {"music.py"})

    def test_a_local_folder_and_runtime_data(self):
        text = ('import os\ndef open_player(url):\n    if True:\n'
                '        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n'
                '        Popen(args(url, os.path.join(root, "browser", "chrome-player")))\n'
                '        Popen([os.path.join(root, "music.py")])\n')
        self.assertEqual(launch_paths("desktop/portable.py", text), {"music.py"})

    def test_a_parameter_hides_the_module_name(self):
        text = 'from pathlib import Path\nroot = Path(__file__).parent\ndef f(root):\n    return root / "x.py"\n'
        self.assertEqual(launch_paths("a.py", text), set())


class TestChecks(unittest.TestCase):
    def test_runtime_data(self):
        for path in ("state/github-token.txt", "cache/worker.lock", "runtime/python", "window.txt", ".source-sha",
                     "player/.payload-id"):
            with self.subTest(path=path):
                self.assertTrue(is_runtime_data(path))
        for path in ("music.py", "desktop/windows/runtime-lock.json", "dev"):
            with self.subTest(path=path):
                self.assertFalse(is_runtime_data(path))

    def test_missing_paths(self):
        found = {"a.cs": {"music.py", "desktop/windows", "gone.py"}, "b.py": {"desktop"}}
        tracked = {"music.py", "desktop/windows/volume.py"}
        self.assertEqual(missing_launch_paths(found, tracked), [("a.cs", "gone.py")])
        self.assertIn("a.cs starts or reads 'gone.py'", missing_message([("a.cs", "gone.py")]))
        self.assertIn("where an installed exe starts or reads it, release an exe first",
                      missing_message([("a.cs", "x")]))

    def test_parser_rot(self):
        # Mutation (c) of #333 as a lasting test: Shell.cs rewritten so that nothing recognisable names its files.
        text = 'var start = new ProcessStartInfo(Python(true), WorkerArguments(Root));'
        found = {"desktop/windows/exe/Shell.cs": launch_paths("desktop/windows/exe/Shell.cs", text)}
        required = {"desktop/windows/exe/Shell.cs": {"music.py"}, "gone.cs": {"x.py"}}
        self.assertEqual(parser_rot(found, required),
                         [("desktop/windows/exe/Shell.cs", "music.py"), ("gone.cs", "x.py")])
        self.assertIn("update csharp_launch_paths", rot_message(parser_rot(found, required)))

    def test_unplaced(self):
        unplaced = {"a.cs": [(7, "music.py"), (9, "helper.py")], "b.cs": []}
        known = {("a.cs", "helper.py"): "in Program Files", ("b.cs", "gone.py"): "removed since"}
        new, stale = unplaced_sources(unplaced, known)
        self.assertEqual(new, [("a.cs", 7, "music.py")])
        self.assertEqual(stale, [("b.cs", "gone.py")])
        message = unplaced_message(new, stale)
        self.assertIn("a.cs line 7: 'music.py' names a source file", message)
        self.assertIn("teach csharp_launch_paths that base", message)
        self.assertIn("CS_UNPLACED_KNOWN lists 'gone.py' in b.cs", message)

    def test_frozen(self):
        frozen = {"music.py": "the exe starts it", "desktop/windows/volume.py": "keys.py imports it",
                  "updates.py": "an old worker starts it"}
        self.assertEqual(missing_frozen(frozen, {"music.py", "volume/flow.py"}),
                         ["desktop/windows/volume.py", "updates.py"])
        message = frozen_message(["desktop/windows/volume.py", "updates.py"], frozen)
        # Each file gives its own reason; no claim that applies to only some of them is made about all of them.
        self.assertIn("desktop/windows/volume.py is no longer tracked at this path, but keys.py imports it", message)
        self.assertIn("updates.py is no longer tracked at this path, but an old worker starts it", message)
        self.assertNotIn("the exe starts it", message)
        self.assertNotIn("nstalled exes start", message)
        self.assertIn("stub left at the old path and, where an installed exe starts or reads it, an exe release first",
                      message)


# ---- tests: the real repository --------------------------------------------------------------------------------------

class TestRepository(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracked = tracked_files()
        cls.found = repository_launch_paths(cls.tracked)
        cls.unplaced = repository_unplaced(cls.tracked)

    def test_every_launcher_is_tracked(self):
        gone = sorted({*LAUNCHERS, *REQUIRED} - self.tracked)
        self.assertEqual(gone, [], f"these launchers are not tracked any more. If one moved, update LAUNCHERS and "
                                   f"REQUIRED in {THIS} to its new path (and check that installed exes do not start "
                                   f"it by the old one). If one was deleted on purpose, take it out of LAUNCHERS and "
                                   f"REQUIRED there, and first make sure nothing already installed or running still "
                                   f"starts it: an installed exe (desktop/windows/exe/*.cs at its release), the Task "
                                   f"Scheduler entry from install-startup.ps1, or an old worker's restart code "
                                   f"(updates.py); if something does, leave a stub at its path ({SECTION}).")

    def test_every_launch_path_is_tracked(self):
        missing = missing_launch_paths(self.found, self.tracked)
        self.assertFalse(missing, missing_message(missing))

    def test_the_extractor_still_finds_what_each_launcher_starts(self):
        rot = parser_rot(self.found, REQUIRED)
        new, stale = unplaced_sources(self.unplaced, CS_UNPLACED_KNOWN)
        messages = ([rot_message(rot)] if rot else []) + ([unplaced_message(new, stale)] if new or stale else [])
        if messages:
            self.fail("\n\n".join(messages))

    def test_frozen_files_stay_at_their_paths(self):
        missing = missing_frozen(FROZEN, self.tracked)
        self.assertFalse(missing, frozen_message(missing, FROZEN))


if __name__ == "__main__":
    unittest.main()
