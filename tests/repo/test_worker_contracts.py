"""What the exe, the keys and the page rely on when they talk to the worker (#334, step 0.3 of the module plan, #14).

The worker (server.py) answers HTTP on 127.0.0.1:8791. The programs that call it do not change together with it: an
installed exe keeps its copy of the shell until it updates itself (auto_exe is off by default, AGENTS.md section 4),
keys.py and the open page pick up a worker change only after it is applied, and the Windows build smoke test calls the
worker in CI. Stage 2 of the plan moves each route's handler out of server.py into its module; this test makes sure
such a move cannot silently drop or rename what one of them uses.

  ROUTES           every route the worker answers, with the function that answers it. It is a snapshot: a new route,
                   a dropped one or a handler moved to another module changes it, on purpose.
  EXE_CALLS        the requests the exe sends and the page it opens in its window
  EXE_READS        the keys the exe reads from the worker's answers (and EXE_SETTINGS, the update settings)
  EXE_SENDS        the "action" values the exe puts into request bodies
  COMMANDS         the commands the page accepts from GET /api/cmd, and COMMAND_SENDERS, who sends them
  FOREIGN_API_PATHS  production Python files whose "/api/..." strings name another service's API

The test also checks that every worker path named by the page, the UI blocks, the production Python, the exe sources
and the CI workflows is a route the worker answers.

Not yet here (#334): the /api/volume* routes, the volume key commands (volup, voldown, volcancel) and the answers of
POST /api/cmd that keys.py reads. The volume module's switch (#328) changes them now, and its
tests/volume/test_keys_contract.py pins the keys' side of them. This test leaves them out until it merges.

Every reader here is static (the syntax tree of the Python sources, the text of the C#, HTML and JavaScript ones),
except the /api/update answer, which comes from calling updates.status() with no settings file.
"""
import ast
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.paths import CACHE, ROOT
from tests.repo.test_module_boundaries import worker_paths

THIS = "tests/repo/test_worker_contracts.py"
SERVER = "server.py"
PAGE = "player.html"
EXE = "desktop/windows/exe/"
NOT_PRODUCTION = ("tests/", "dev/", "experiments/", ".github/")
SECTION = "AGENTS.md section 4, \"A merge to main reaches the owner's live player\""

# Left out until the volume module's switch (#328) merges; see the module docstring.
VOLUME_PATHS = "/api/volume"          # a prefix: /api/volume, /api/volume-wait, /api/volume-event, /api/volume/...
VOLUME_COMMANDS = {"volup", "voldown", "volcancel"}

# {"METHOD path": "module.function"}: the function that does the work, for a lambda the first function it calls, for a
# wrapper such as in_background(player.on_rate) the function it wraps. "/app/*" and "/ui/*" are the folders the page's
# own files are served from. The /api/volume* routes are left out (see above).
ROUTES = {
    # the window and the page's files
    "GET /": "server.get_page",
    "GET /video": "server.Handler.do_GET",
    "GET /app/*": "server.Handler.do_GET",
    "GET /ui/*": "server.Handler.do_GET",
    "GET /api/ui-version": "server.ui_version",
    "GET /api/ui-blocks": "server.ui_blocks",
    # the exe: is the worker up and whose is it, the tray, updates
    "GET /api/ping": "server.get_ping",
    "GET /api/accounts": "server.account_states",
    "GET /api/update": "updates.status",
    "POST /api/update": "server.post_update",
    "POST /api/drive-login": "server.post_drive_login",
    "POST /api/youtube-login": "server.post_youtube_login",
    "GET /api/ffmpeg": "ffmpeg_tool.status",
    "POST /api/ffmpeg": "server.post_ffmpeg",
    # playing: the queue, the audio, what the page reports
    "GET /api/next": "server.get_next",
    "GET /api/audio": "server.get_audio",
    "GET /api/guest": "guest_catalog.tracks",
    "POST /api/guest-active": "server.post_guest_active",
    "POST /api/event": "server.post_event",
    "POST /api/rate": "player.on_rate",
    "GET /api/feedback": "player.recent_feedback",
    "POST /api/feedback": "player.on_feedback",
    "POST /api/startup": "server.post_startup",
    "POST /api/start-timing": "server.post_start_timing",
    # the open windows and their commands
    "GET /api/cmd": "server.get_cmd",
    "POST /api/cmd": "server.post_cmd",
    "POST /api/bye": "server.post_bye",
    "GET /api/alive": "page_bus.alive",
    # what the page shows besides the track
    "GET /api/track": "player.track_info",
    "GET /api/track-media": "server.get_track_media",
    "GET /api/stats": "player.stats",
    "GET /api/jev-usage": "server.get_jev_usage",
    "GET /api/downloads": "local_audio.download_progress",
    "GET /api/resources": "resource_usage.snapshot",
}

# The requests the exe sends, as {"METHOD path": where and why}. The test reads which paths the exe sources name; the
# method of each is written down here. An entry stays when the exe in this repository stops using it: exes already
# installed keep calling it until they update themselves (auto_exe is off by default). Delete one only once the
# owner says no installed exe needs it.
EXE_CALLS = {
    "GET /": "the window opens the page (Shell.cs, PlayerUrl)",
    "GET /api/ping": "is a worker up on 8791, and is it this folder's: root and pid (Shell.cs; WorkerStart.cs)",
    "GET /api/accounts": "the tray: sign-ins, ffmpeg, the computer's load (Accounts.cs, every 30 s and on opening)",
    "GET /api/update": "the title-bar pill and the update menu (Frame.cs UpdateFeed, every 10 s)",
    "POST /api/update": "check now, apply now, the three auto-update settings (Frame.cs UpdateFeed.Send)",
    "POST /api/drive-login": "the tray's Google Drive sign-in (Shell.cs)",
    "POST /api/youtube-login": "the tray's YouTube Music sign-in through Firefox (Shell.cs)",
    "POST /api/ffmpeg": "the tray's ffmpeg choice (Shell.cs)",
}

# The keys the exe reads from the answer of each GET route; like EXE_CALLS, an entry outlives its last reader in this
# repository's exe. The worker must keep sending each of them.
EXE_READS = {
    "/api/ping": {"root", "pid"},
    "/api/accounts": {"drive", "youtube", "firefox", "ffmpeg", "ffmpeg_version", "ffmpeg_source", "cpu", "cpu_peak",
                      "ram_mib"},
    "/api/update": {"mode", "current", "latest", "behind", "subjects", "restart", "waiting", "error", "busy",
                    "boundary_at", "settings"},
}
# The keys of "settings" in the /api/update answer that the exe shows as menu checks and sends back in
# POST /api/update {"settings": {...}}; the worker keeps only the keys it knows (updates.save_settings).
EXE_SETTINGS = {"auto_web", "auto_core", "auto_exe"}

# Where the exe sources read each answer: (one file or None for every exe file, the pattern of a key read).
EXE_READERS = {
    "/api/ping": [(EXE + "Shell.cs", r'\bdata\s*\.\s*TryGetValue\(\s*"(\w+)"')],
    "/api/accounts": [(None, r'\bAccounts\s*\.\s*Text\(\s*"(\w+)"\s*\)')],
    "/api/update": [(None, r'\b[Ff]eed\s*\.\s*(?:Text|Number|List)\(\s*"(\w+)"\s*\)'),
                    (EXE + "Frame.cs", r'\bState\s*\.\s*TryGetValue\(\s*"(\w+)"')],
}
SETTINGS_READERS = [r'\b[Ff]eed\s*\.\s*Setting\(\s*"(\w+)"\s*\)', r'\bAddSetting\([^;]*?,\s*"(\w+)"\s*\)\s*;']

# The "action" values the exe sends in a request body, by route; an entry outlives its last sender, as in EXE_CALLS.
EXE_SENDS = {
    "POST /api/ffmpeg": {"system", "folder", "keep"},
    "POST /api/update": {"check", "apply"},
}
# Where the exe sources send each body: the pattern of a call whose first or second argument is the body literal.
SEND_READERS = {
    "POST /api/ffmpeg": r'\bPost\(\s*"api/ffmpeg"\s*,\s*("(?:[^"\\\n]|\\.)*")\s*\)',
    "POST /api/update": r'\b[Ff]eed\s*\.\s*Send\(\s*("(?:[^"\\\n]|\\.)*")\s*\)',
}

# The commands the page accepts from GET /api/cmd (player.html, function command), as {command: who sends it}. Five
# have no sender in the player today; tests send them, and the page keeps them until an issue removes them.
COMMANDS = {
    "altx": "keys.py: a tap on the skip key; a second tap within 200 ms restores the previous track (the page)",
    "pausetoggle": "keys.py: the skip key held 600 ms",
    "yield": "the worker: when a page starts playing, page_bus.set_active tells every other page to step back",
    "pause": "no sender in the player; tests/page and tests/visual send it",
    "resume": "no sender in the player; tests/page sends it",
    "next": "no sender in the player; tests/desktop, tests/core and tests/visual send it",
    "altc": "no sender in the player (the like key of the old Alt+C); tests/visual sends it",
    "reload": "no sender in the player or its tests",
}
# The production files that send page commands, and which. keys.py posts {"cmd": ...} to /api/cmd, which the worker
# hands to the active page (server.post_cmd); page_bus puts "yield" into the other pages' queues itself.
COMMAND_SENDERS = {
    "desktop/windows/hotkeys/keys.py": {"altx", "pausetoggle"},
    "page_bus.py": {"yield"},
}

# Production Python files whose strings starting with "/api/" are paths of another service, not of the worker.
FOREIGN_API_PATHS = {
    "sources/tiktok.py": "TikTok's web API (/api/recommend/item_list/, /api/commit/, /api/stats/)",
}


# ---- reading files ----------------------------------------------------------------------------------------------

def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in out.decode("utf-8").split("\0") if name and (ROOT / name).is_file()]


def module_file(module):
    """The file of a dotted module name: player -> player.py, track_media -> track_media/__init__.py."""
    path = module.replace(".", "/")
    return path + "/__init__.py" if (ROOT / path / "__init__.py").exists() else path + ".py"


# ---- the worker's routes ----------------------------------------------------------------------------------------

def _module_statements(tree):
    """The statements that run when the module loads: the top level and the bodies of its if, try and with blocks,
    not functions or classes."""
    pending = list(tree.body)
    while pending:
        node = pending.pop(0)
        yield node
        if isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            for field in ("body", "orelse", "finalbody"):
                pending.extend(getattr(node, field, []))
            for handler in getattr(node, "handlers", []):
                pending.extend(handler.body)


def imported_names(tree):
    """{name an import binds at load time: the dotted module or object it names}."""
    names = {}
    for node in _module_statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    first = alias.name.split(".")[0]
                    names[first] = first
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id, *reversed(parts)])
    return None


def _named(node, module, imported, defined):
    """The dotted name of the function a Name or an attribute chain refers to, or None (a parameter, a local)."""
    dotted = _dotted(node)
    if dotted is None:
        return None
    first, _, rest = dotted.partition(".")
    if first in defined and not rest:
        return f"{module}.{first}"
    if first in imported:
        return imported[first] + ("." + rest if rest else "")
    return None


def answering_function(value, module, imported, defined):
    """The function that answers for one value of a route table, as "module.function": a function named directly;
    for a wrapper call such as in_background(player.on_rate), the function it wraps; for a lambda, the first function
    it calls (in the order of the syntax tree) that is defined in the module or imported, so h._json(...) and
    qs.get(...) are passed over."""
    if isinstance(value, (ast.Name, ast.Attribute)):
        return _named(value, module, imported, defined)
    if isinstance(value, ast.Call):
        for arg in value.args:
            if isinstance(arg, (ast.Name, ast.Attribute)):
                found = _named(arg, module, imported, defined)
                if found:
                    return found
        return None
    if isinstance(value, ast.Lambda):
        for node in ast.walk(value.body):
            if isinstance(node, ast.Call):
                found = _named(node.func, module, imported, defined)
                if found:
                    return found
    return None


def _literal_prefix(pattern):
    """The fixed start of a regular expression that matches a path, such as "/ui/" for r"^/ui/([\\w-]+)\\.js$"."""
    match = re.match(r"\^?(/[\w/\-]*)", pattern)
    return match.group(1) if match else None


def served_routes(source, module="server"):
    """{"METHOD path": answering function} for every route the worker serves: the string keys of each <METHOD>_ROUTES
    dict, and the paths a request method (do_GET, do_POST) of a handler class compares the request's path with:
    == "/video" as "GET /video", .startswith("/app/") and a compiled pattern's .match as "GET /app/*" and
    "GET /ui/*", answered by that method."""
    tree = ast.parse(source)
    imported = imported_names(tree)
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    patterns = {}
    routes = {}
    for node in _module_statements(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not isinstance(target, ast.Name):
                continue
            if target.id.endswith("_ROUTES") and isinstance(node.value, ast.Dict):
                method = target.id[:-len("_ROUTES")]
                for key, value in zip(node.value.keys, node.value.values):
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        routes[f"{method} {key.value}"] = answering_function(value, module, imported, defined)
            elif (isinstance(node.value, ast.Call) and _dotted(node.value.func) == "re.compile" and node.value.args
                  and isinstance(node.value.args[0], ast.Constant) and isinstance(node.value.args[0].value, str)):
                patterns[target.id] = node.value.args[0].value
    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef):
            continue
        for function in cls.body:
            if not (isinstance(function, ast.FunctionDef) and re.fullmatch(r"do_[A-Z]+", function.name)):
                continue
            method, answer = function.name[3:], f"{module}.{cls.name}.{function.name}"
            for node in ast.walk(function):
                path = None
                if isinstance(node, ast.Compare) and any(isinstance(op, ast.Eq) for op in node.ops):
                    sides = [node.left, *node.comparators]
                    if any(isinstance(s, ast.Attribute) and s.attr == "path" for s in sides):
                        path = next((s.value for s in sides if isinstance(s, ast.Constant)
                                     and isinstance(s.value, str) and s.value.startswith("/")), None)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
                    receiver, arg = node.func.value, node.args[0]
                    if (node.func.attr == "startswith" and isinstance(receiver, ast.Attribute)
                            and receiver.attr == "path" and isinstance(arg, ast.Constant)
                            and isinstance(arg.value, str)):
                        path = arg.value + "*" if arg.value.endswith("/") else arg.value
                    elif (node.func.attr in ("match", "fullmatch") and isinstance(receiver, ast.Name)
                          and receiver.id in patterns and isinstance(arg, ast.Attribute) and arg.attr == "path"):
                        prefix = _literal_prefix(patterns[receiver.id])
                        path = prefix + "*" if prefix and prefix.endswith("/") else prefix
                if path:
                    routes.setdefault(f"{method} {path}", answer)
    return routes


def is_volume(route):
    return route.split(" ", 1)[-1].startswith(VOLUME_PATHS)


def route_problems(found, pinned):
    """found: served_routes() without the volume routes; pinned: ROUTES."""
    problems = []
    for route in sorted(set(found) - set(pinned)):
        problems.append(f"The worker serves {route}, answered by {found[route]}, which ROUTES in {THIS} does not list: "
                        f"add '{route}': '{found[route]}' (the test reads the answering function from "
                        f"{SERVER}; if it says None, name the function in the route table or call it from the lambda).")
    for route in sorted(set(pinned) - set(found)):
        problems.append(f"ROUTES in {THIS} lists {route}, but the worker no longer serves it. If a handler move "
                        f"dropped it, put it back: the exe, keys.py, the page or CI may call it (the other tests here "
                        f"say which). If it was retired on purpose and nothing calls it, delete its entry.")
    for route in sorted(set(found) & set(pinned)):
        if found[route] != pinned[route]:
            problems.append(f"{route} is answered by {found[route]}, but ROUTES in {THIS} says {pinned[route]}. If you "
                            f"moved its handler on purpose, change the entry to '{found[route]}'.")
    return problems


def served(route, routes):
    """True when routes (served_routes()) answer route, "METHOD path", directly or under a folder ("GET /app/*")."""
    method, path = route.split(" ", 1)
    if route in routes:
        return True
    return any(r.endswith("/*") and r.split(" ", 1)[0] == method and path.startswith(r.split(" ", 1)[1][:-1])
               for r in routes)


def served_path(path, routes):
    """True when routes answer path with any method."""
    return any(served(f"{route.split(' ', 1)[0]} {path}", routes) for route in routes)


# ---- what the worker answers ------------------------------------------------------------------------------------

def function_node(answer):
    """(file, FunctionDef) of a "module.function" answer, for a function defined at the module's top level."""
    module, _, name = answer.rpartition(".")
    path = module_file(module)
    tree = ast.parse(read(path))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return path, node
    return path, None


def _own_nodes(function):
    """The nodes of a function's body, without those of the functions and lambdas defined inside it."""
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    pending = [node for node in function.body if not isinstance(node, nested)]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, nested))


def literal_answer_keys(function):
    """(keys, [lines]) of what a function answers with: the keys of each dict literal it returns, directly or through
    h._json({...}); lines are the returns that answer with something else, whose keys this reader cannot see."""
    keys, unread = set(), []
    for node in _own_nodes(function):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "_json":
            value = value.args[0] if value.args else None
        if isinstance(value, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                                               for k in value.keys):
            keys.update(k.value for k in value.keys)
        else:
            unread.append(node.lineno)
    return keys, sorted(unread)


def update_answer():
    """What GET /api/update answers (updates.status), with no settings file: the defaults."""
    import updates
    with tempfile.TemporaryDirectory(dir=CACHE) as folder, \
            mock.patch.object(updates, "SETTINGS", Path(folder) / "update-settings.json"):
        return updates.status()


def answer_keys(route, routes):
    """(keys, problem or None) of the answer of a GET route, read from the function that answers it (routes:
    served_routes()). /api/update is answered by calling updates.status(): its keys come from a dict the module keeps,
    which a static reader cannot follow."""
    answer = routes.get(f"GET {route}")
    if answer is None:
        return set(), f"the worker does not serve GET {route}"
    if answer == "updates.status":
        return set(update_answer()), None
    path, function = function_node(answer)
    if function is None:
        return set(), f"{answer}, which answers GET {route}, is not a top-level function of {path}"
    keys, unread = literal_answer_keys(function)
    if unread:
        return keys, (f"{answer} ({path}) answers GET {route} with something other than a dict literal at line(s) "
                      f"{', '.join(map(str, unread))}, so this test cannot read its keys: answer with a dict literal, "
                      f"or teach answer_keys() in {THIS} to read it")
    return keys, None


def accepted_actions(answer):
    """The "action" values the function that answers a POST route accepts: the strings it compares a name `action`
    with (==, in, not in), including a tuple or set it names in another module, such as ffmpeg_tool.ACTIONS."""
    path, function = function_node(answer)
    if function is None:
        return set()
    accepted = set()
    for node in _own_nodes(function):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "action"):
            continue
        for op, other in zip(node.ops, node.comparators):
            if isinstance(op, (ast.Eq, ast.NotEq)) and isinstance(other, ast.Constant):
                accepted.add(other.value)
            elif isinstance(op, (ast.In, ast.NotIn)):
                accepted.update(_constant_strings(other, path))
    return accepted


def _constant_strings(node, path):
    """The strings of a tuple, list or set literal, or of a module-level one a Name or module.NAME refers to."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    dotted = _dotted(node)
    if not dotted:
        return set()
    if "." in dotted:
        module, name = dotted.rsplit(".", 1)
        imported = imported_names(ast.parse(read(path)))
        path = module_file(imported.get(module, module))
    else:
        name = dotted
    for statement in _module_statements(ast.parse(read(path))):
        if (isinstance(statement, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                      for t in statement.targets)):
            return _constant_strings(statement.value, path)
    return set()


# ---- the exe ----------------------------------------------------------------------------------------------------

_CS_COMMENT_OR_LITERAL = re.compile(r'//[^\n]*|/\*.*?\*/|@"(?:[^"]|"")*"|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)+\'',
                                    re.S)
_CS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}


def csharp_code(text):
    """C# source with its comments blanked out (newlines kept, so offsets and lines stay); literals stay."""
    return _CS_COMMENT_OR_LITERAL.sub(
        lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith("/") else m.group(), text)


def csharp_literal(token):
    """The value of one C# string literal token: "a\\"b" or @"a""b"."""
    if token.startswith("@"):
        return token[2:-1].replace('""', '"')
    return re.sub(r"\\(.)", lambda m: _CS_ESCAPES.get(m.group(1), m.group(1)), token[1:-1])


def csharp_strings(code):
    """(line, value) of each string literal of comment-free C# code (csharp_code())."""
    found = []
    for match in _CS_COMMENT_OR_LITERAL.finditer(code):
        token = match.group()
        if token.startswith(('"', '@"')):
            found.append((code.count("\n", 0, match.start()) + 1, csharp_literal(token)))
    return found


_LOOPBACK_URL = re.compile(r"https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(/[\w\-./]*)?(?:[?#].*)?\Z", re.I)


def exe_paths(code):
    """{worker path: [lines]} the exe code names: a relative "api/..." string (the exe joins it to PlayerUrl,
    "http://127.0.0.1:8791/"), and the path of a URL on this machine, so PlayerUrl itself is "/"."""
    paths = {}
    for line, value in csharp_strings(code):
        path = None
        if re.fullmatch(r"api(?:/[\w\-./]*)?", value):
            path = "/" + value
        else:
            url = _LOOPBACK_URL.match(value)
            if url:
                path = url.group(1) or "/"
        if path:
            paths.setdefault(path, []).append(line)
    return paths


def exe_reads(codes):
    """{route: {key}} of the keys the exe code reads from each answer (EXE_READERS); codes: {file: csharp_code()}."""
    reads = {}
    for route, readers in EXE_READERS.items():
        keys = reads.setdefault(route, set())
        for only, pattern in readers:
            for name, code in codes.items():
                if only in (None, name):
                    keys.update(re.findall(pattern, code))
    return reads


def exe_settings(codes):
    return {key for code in codes.values() for pattern in SETTINGS_READERS for key in re.findall(pattern, code)}


def exe_sends(codes):
    """{route: {action}} of the "action" values of the JSON bodies the exe code sends (SEND_READERS)."""
    sends = {}
    for route, pattern in SEND_READERS.items():
        actions = sends.setdefault(route, set())
        for code in codes.values():
            for token in re.findall(pattern, code):
                try:
                    body = json.loads(csharp_literal(token))
                except ValueError:
                    continue
                if isinstance(body, dict) and isinstance(body.get("action"), str):
                    actions.add(body["action"])
    return sends


def call_problems(found, pinned, routes):
    """found: {path: [(file, line)]} the exe names; pinned: EXE_CALLS; routes: served_routes()."""
    problems = []
    pinned_paths = {route.split(" ", 1)[1] for route in pinned}
    for path, places in sorted(found.items()):
        if path not in pinned_paths:
            at = ", ".join(f"{name}:{line}" for name, line in places)
            problems.append(f"{at} names the worker path {path}, which EXE_CALLS in {THIS} does not list: add it with "
                            f"its method and what the exe does with it, so moving its handler cannot drop it.")
    for route in sorted(pinned):
        if not served(route, routes):
            problems.append(f"The exe calls {route} (EXE_CALLS in {THIS}: {pinned[route]}), but the worker no longer "
                            f"serves it. Installed exes keep calling it until they update themselves ({SECTION}): "
                            f"serve it again.")
    return problems


def read_problems(found, pinned, produced):
    """found: exe_reads(); pinned: EXE_READS; produced: {route: (keys, problem or None)} from answer_keys()."""
    problems = []
    for route in sorted(set(found) | set(pinned)):
        for key in sorted(found.get(route, set()) - pinned.get(route, set())):
            problems.append(f"The exe reads '{key}' from the answer of GET {route}, which EXE_READS in {THIS} does not "
                            f"list: add it, so the worker cannot stop sending it unnoticed.")
        keys, problem = produced.get(route, (set(), f"no answer was read for GET {route}"))
        if problem:
            problems.append(f"Cannot check what the exe reads from GET {route}: {problem}.")
            continue
        for key in sorted(pinned.get(route, set()) - keys):
            problems.append(f"The worker's answer to GET {route} no longer has '{key}', which the exe reads (EXE_READS "
                            f"in {THIS}). Installed exes keep reading it until they update themselves ({SECTION}): "
                            f"send it again.")
    return problems


def settings_problems(found, pinned, produced):
    """found: exe_settings(); pinned: EXE_SETTINGS; produced: the keys of "settings" in the /api/update answer."""
    problems = []
    for key in sorted(found - pinned):
        problems.append(f"The exe reads or sends the update setting '{key}', which EXE_SETTINGS in {THIS} does not "
                        f"list: add it.")
    for key in sorted(pinned - produced):
        problems.append(f"The /api/update answer's settings no longer have '{key}', which the exe shows and sends back "
                        f"(EXE_SETTINGS in {THIS}); updates.save_settings drops a key it does not know, so the exe's "
                        f"menu check would do nothing. Keep it in updates.DEFAULTS.")
    return problems


def send_problems(found, pinned, accepted):
    """found: exe_sends(); pinned: EXE_SENDS; accepted: {route: actions the worker accepts}."""
    problems = []
    for route in sorted(set(found) | set(pinned)):
        for action in sorted(found.get(route, set()) - pinned.get(route, set())):
            problems.append(f"The exe sends {route} with action '{action}', which EXE_SENDS in {THIS} does not list: "
                            f"add it.")
        for action in sorted(pinned.get(route, set()) - accepted.get(route, set())):
            problems.append(f"The worker no longer accepts action '{action}' in {route}, which the exe sends "
                            f"(EXE_SENDS in {THIS}). Installed exes keep sending it until they update themselves "
                            f"({SECTION}): accept it again.")
    return problems


# ---- the page's commands ----------------------------------------------------------------------------------------

def page_commands(source):
    """(commands, found): the strings the page's command dispatcher (function command(c) in player.html) compares
    c.cmd with, and whether the dispatcher was found at all."""
    start = re.search(r"function\s+command\s*\(\s*(\w+)\s*\)\s*\{", source)
    if not start:
        return set(), False
    depth, i = 1, start.end()
    while i < len(source) and depth:
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        i += 1
    body = source[start.end():i]
    name = re.escape(start.group(1))
    return {m.group(2) for m in re.finditer(name + r"\.cmd\s*===?\s*(['\"])(\w+)\1", body)}, True


def python_commands(path, source):
    """The page commands one production Python file sends: the constant "cmd" of a dict literal (a request body for
    POST /api/cmd, as keys.py sends), a constant passed to page_bus.send() or <...>.bus.send(), and in page_bus.py a
    constant put into a command queue."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "cmd" and isinstance(value, ast.Constant)
                        and isinstance(value.value, str)):
                    found.add(value.value)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args
              and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            receiver = (_dotted(node.func.value) or "").split(".")[-1]
            if node.func.attr == "send" and receiver in ("page_bus", "bus"):
                found.add(node.args[0].value)
            elif node.func.attr == "put" and path == "page_bus.py":
                found.add(node.args[0].value)
    return found


def command_problems(handled, senders, pinned, pinned_senders):
    """handled: page_commands() without the volume ones; senders: {file: commands} without the volume ones;
    pinned: COMMANDS; pinned_senders: COMMAND_SENDERS."""
    problems = []
    for command in sorted(set(handled) - set(pinned)):
        problems.append(f"{PAGE} accepts the command '{command}', which COMMANDS in {THIS} does not list: add it with "
                        f"who sends it.")
    for command in sorted(set(pinned) - set(handled)):
        problems.append(f"{PAGE} no longer accepts the command '{command}' (COMMANDS in {THIS}: {pinned[command]}). If "
                        f"a sender still sends it, the page now ignores it silently: handle it again. If nothing sends "
                        f"it any more, delete its entry.")
    for name in sorted(set(senders) | set(pinned_senders)):
        sent, listed = senders.get(name, set()), pinned_senders.get(name, set())
        for command in sorted(sent - listed):
            problems.append(f"{name} sends the page command '{command}', which COMMAND_SENDERS['{name}'] in {THIS} "
                            f"does not list: add it, and to COMMANDS if it is new.")
        for command in sorted(listed - sent):
            problems.append(f"COMMAND_SENDERS['{name}'] in {THIS} lists '{command}', but {name} no longer sends it: "
                            f"delete it there, and say in COMMANDS who sends it now.")
        for command in sorted(sent - set(handled)):
            problems.append(f"{name} sends the page command '{command}', which {PAGE} does not accept: the page "
                            f"ignores it silently. Handle it in function command(c), or stop sending it.")
    return problems


# ---- every worker path the player names -------------------------------------------------------------------------

_API_PATH = re.compile(r"(/api(?:/[\w\-./]*)?)")
_WORKFLOW_URL = re.compile(r"(?:127\.0\.0\.1|localhost):8791(/[\w\-./]*)")


def python_paths(source):
    """{worker path: [lines]} a Python file names: a string that starts with "/api", or a URL on this machine's
    port 8791; the query is dropped ("/api/audio?v=" is /api/audio)."""
    paths = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        value = node.value
        url = re.match(r"https?://(?:127\.0\.0\.1|localhost):8791(/[\w\-./]*)", value)
        match = url or re.match(r"/api(?:/[\w\-./]*)?(?![\w\-])", value)
        if match:
            path = (url.group(1) if url else match.group()).rstrip("/") or "/"
            paths.setdefault(path, []).append(node.lineno)
    return paths


def workflow_paths(text):
    paths = {}
    for number, line in enumerate(text.splitlines(), 1):
        for match in _WORKFLOW_URL.finditer(line):
            paths.setdefault(match.group(1), []).append(number)
    return paths


def path_problems(named, routes):
    """named: {file: {path: [lines]}}; routes: served_routes()."""
    problems = []
    for name, paths in sorted(named.items()):
        for path, lines in sorted(paths.items()):
            if not served_path(path, routes):
                at = ", ".join(f"{name}:{line}" for line in lines)
                problems.append(f"{at} names the worker path {path}, which the worker does not serve: a handler move "
                                f"dropped or renamed its route, or the path is mistyped.")
    return problems


def foreign_problems(production, foreign):
    """production: the tracked production Python files; foreign: FOREIGN_API_PATHS."""
    return [f"FOREIGN_API_PATHS in {THIS} lists {name}, which is not a tracked production Python file: delete it."
            for name in sorted(set(foreign) - set(production))]


# ---- tests on made-up sources -----------------------------------------------------------------------------------

class TestRoutesOnMadeUpServers(unittest.TestCase):
    SOURCE = '''
import re
import updates
import page_bus as bus
from player import on_rate
UI = re.compile(r"^/ui/([a-z-]+)\\.js$")

def get_ping(h, qs):
    return h._json({"ok": True})

def wrap(target):
    return lambda h, body: target(body)

def account_states():
    return {}

GET_ROUTES = {
    "/api/ping": get_ping,
    "/api/update": lambda h, qs: h._json(updates.status(qs.get("x"))),
    "/api/accounts": lambda h, qs: h._json(account_states()),
    "/api/alive": lambda h, qs: h._json(bus.alive()),
    "/api/odd": lambda h, qs: h._json({"x": qs}),
}
POST_ROUTES = {
    "/api/rate": wrap(on_rate),
    "/api/stats": wrap(updates.check),
}

class Handler:
    def do_GET(self):
        if self.path.startswith("/app/"):
            return 1
        if u.path == "/video":
            return 2
        if UI.match(u.path):
            return 3
        if other == "/not-a-path-compare":
            return 4
'''

    def test_each_kind_of_route_value_names_its_function(self):
        routes = served_routes(self.SOURCE)
        self.assertEqual(routes["GET /api/ping"], "server.get_ping")
        self.assertEqual(routes["GET /api/update"], "updates.status")
        self.assertEqual(routes["GET /api/accounts"], "server.account_states")
        self.assertEqual(routes["GET /api/alive"], "page_bus.alive")
        self.assertEqual(routes["POST /api/rate"], "player.on_rate")
        self.assertEqual(routes["POST /api/stats"], "updates.check")

    def test_a_lambda_that_calls_nothing_named_answers_none(self):
        self.assertIsNone(served_routes(self.SOURCE)["GET /api/odd"])

    def test_the_paths_the_request_methods_compare_are_routes(self):
        routes = served_routes(self.SOURCE)
        self.assertEqual(routes["GET /app/*"], "server.Handler.do_GET")
        self.assertEqual(routes["GET /video"], "server.Handler.do_GET")
        self.assertEqual(routes["GET /ui/*"], "server.Handler.do_GET")
        self.assertNotIn("GET /not-a-path-compare", routes)

    def test_served_knows_folders_and_methods(self):
        routes = served_routes(self.SOURCE)
        self.assertTrue(served("GET /app/icon.svg", routes))
        self.assertTrue(served("GET /ui/queue-view.js", routes))
        self.assertFalse(served("POST /api/ping", routes))
        self.assertTrue(served_path("/api/ping", routes))
        self.assertFalse(served_path("/api/gone", routes))

    def test_route_problems_name_added_dropped_and_moved_routes(self):
        problems = route_problems({"GET /a": "server.a", "GET /b": "x.b"}, {"GET /b": "server.b", "GET /c": "x.c"})
        self.assertTrue(any("serves GET /a" in p and "add 'GET /a': 'server.a'" in p for p in problems), problems)
        self.assertTrue(any("lists GET /c" in p and "no longer serves it" in p for p in problems), problems)
        self.assertTrue(any("GET /b is answered by x.b" in p and "says server.b" in p for p in problems), problems)
        self.assertEqual(route_problems({"GET /a": "m.f"}, {"GET /a": "m.f"}), [])

    def test_volume_routes_are_left_for_later(self):
        self.assertTrue(is_volume("GET /api/volume"))
        self.assertTrue(is_volume("POST /api/volume-event"))
        self.assertTrue(is_volume("GET /api/volume/state"))
        self.assertFalse(is_volume("GET /video"))


class TestAnswersOnMadeUpFunctions(unittest.TestCase):
    def function(self, source):
        return ast.parse(source).body[0]

    def test_dict_literals_returned_directly_or_through_json_are_read(self):
        f = self.function('def f(h):\n    if h:\n        return h._json({"a": 1, "b": 2})\n    return {"c": 3}\n')
        self.assertEqual(literal_answer_keys(f), ({"a", "b", "c"}, []))

    def test_a_return_inside_a_nested_function_is_not_the_answer(self):
        f = self.function('def f():\n    def whole(v):\n        return round(v)\n    return {"cpu": whole(1)}\n')
        self.assertEqual(literal_answer_keys(f), ({"cpu"}, []))

    def test_an_answer_that_is_not_a_dict_literal_is_reported(self):
        f = self.function('def f():\n    out = {}\n    return out\n')
        self.assertEqual(literal_answer_keys(f), (set(), [3]))

    def test_read_problems_name_missing_unknown_and_unreadable_keys(self):
        problems = read_problems({"/r": {"a", "new"}}, {"/r": {"a", "gone"}}, {"/r": ({"a"}, None)})
        self.assertTrue(any("reads 'new'" in p for p in problems), problems)
        self.assertTrue(any("no longer has 'gone'" in p and "send it again" in p for p in problems), problems)
        unreadable = read_problems({}, {"/r": {"a"}}, {"/r": (set(), "it is not a dict")})
        self.assertEqual(len(unreadable), 1)
        self.assertIn("Cannot check", unreadable[0])

    def test_an_entry_the_exe_no_longer_reads_may_stay(self):
        self.assertEqual(read_problems({"/r": set()}, {"/r": {"old"}}, {"/r": ({"old"}, None)}), [])

    def test_settings_problems(self):
        problems = settings_problems({"auto_web", "auto_new"}, {"auto_web", "auto_gone"}, {"auto_web"})
        self.assertTrue(any("'auto_new'" in p and "add it" in p for p in problems), problems)
        self.assertTrue(any("'auto_gone'" in p and "updates.DEFAULTS" in p for p in problems), problems)


class TestExeOnMadeUpSources(unittest.TestCase):
    CS = r'''
    // The worker's "api/old" in a comment is not a call.
    public const string PlayerUrl = "http://127.0.0.1:8791/";
    /* "api/also-old" */
    var a = web.DownloadString(Program.PlayerUrl + "api/accounts");
    Accounts.Post("api/ffmpeg", "{\"action\":\"keep\"}");
    Accounts.Post(@"api/drive-login");
    string drive = Accounts.Text("drive");   // Accounts.Text("commented")
    if (data.TryGetValue("root", out r)) {}
    int n = Feed.Number("behind"); string m = feed.Text("mode"); var l = Updates.Feed.List("subjects");
    bool b = Feed.Setting("auto_exe"); AddSetting(items, "Автообновление (веб)", "auto_web");
    Feed.Send("{\"action\":\"check\"}");
    Feed.Send("{\"settings\":{\"" + key + "\":true}}");
    var other = "https://api.github.com/repos/x";
'''

    def setUp(self):
        self.code = csharp_code(self.CS)

    def test_comments_are_blanked_and_lines_kept(self):
        self.assertNotIn("api/old", self.code)
        self.assertNotIn("api/also-old", self.code)
        self.assertEqual(self.code.count("\n"), self.CS.count("\n"))

    def test_the_paths_the_exe_names(self):
        paths = exe_paths(self.code)
        self.assertEqual(set(paths), {"/", "/api/accounts", "/api/ffmpeg", "/api/drive-login"})
        self.assertEqual(paths["/api/accounts"], [5])

    def test_the_keys_the_exe_reads(self):
        reads = exe_reads({EXE + "Shell.cs": self.code, EXE + "Frame.cs": 'State.TryGetValue("settings", out all)'})
        self.assertEqual(reads["/api/accounts"], {"drive"})
        self.assertEqual(reads["/api/ping"], {"root"})
        self.assertEqual(reads["/api/update"], {"behind", "mode", "subjects", "settings"})

    def test_the_ping_reader_reads_only_the_shell(self):
        self.assertEqual(exe_reads({EXE + "Other.cs": self.code})["/api/ping"], set())

    def test_the_settings_and_actions_the_exe_sends(self):
        codes = {EXE + "Frame.cs": self.code}
        self.assertEqual(exe_settings(codes), {"auto_exe", "auto_web"})
        self.assertEqual(exe_sends(codes), {"POST /api/ffmpeg": {"keep"}, "POST /api/update": {"check"}})

    def test_call_problems(self):
        routes = {"GET /api/ping": "server.get_ping"}
        found = {"/api/ping": [("Shell.cs", 1)], "/api/new": [("Shell.cs", 2)]}
        problems = call_problems(found, {"GET /api/ping": "why", "POST /api/gone": "why"}, routes)
        self.assertTrue(any("Shell.cs:2 names the worker path /api/new" in p for p in problems), problems)
        self.assertTrue(any("calls POST /api/gone" in p and "serve it again" in p for p in problems), problems)
        self.assertEqual(len(problems), 2)

    def test_send_problems(self):
        problems = send_problems({"POST /r": {"a", "b"}}, {"POST /r": {"a", "c"}}, {"POST /r": {"a"}})
        self.assertTrue(any("action 'b'" in p and "add it" in p for p in problems), problems)
        self.assertTrue(any("no longer accepts action 'c'" in p for p in problems), problems)


class TestCommandsOnMadeUpSources(unittest.TestCase):
    PAGE = '''
function other(c){ if(c.cmd==='notmine')x() }
function command(c){
  if(c.cmd==='pause')emergencyPause(); else if(c.cmd === "next"){ nextTrack('early') }
  if(c.cmd==='reload'&&!emergencyPaused)location.reload()
}
function after(c){ if(c.cmd==='later')y() }
'''

    def test_the_dispatcher_and_only_the_dispatcher_is_read(self):
        self.assertEqual(page_commands(self.PAGE), ({"pause", "next", "reload"}, True))

    def test_a_page_without_the_dispatcher_says_so(self):
        self.assertEqual(page_commands("function commands(c){}"), (set(), False))

    def test_python_senders(self):
        keys = 'def f(self):\n    self.send({"cmd": "altx"})\n    self.send({"cmd": x})\n    post({"other": "y"})\n'
        self.assertEqual(python_commands("keys.py", keys), {"altx"})
        bus = 'def f(q):\n    q.put("yield")\n'
        self.assertEqual(python_commands("page_bus.py", bus), {"yield"})
        self.assertEqual(python_commands("other.py", bus), set())
        owner = 'def f(self):\n    self.bus.send("volup")\n    page_bus.send("next")\n    sock.send("data")\n'
        self.assertEqual(python_commands("volume/owner.py", owner), {"volup", "next"})

    def test_command_problems(self):
        pinned = {"altx": "keys", "gone": "nobody"}
        listed = {"keys.py": {"altx", "old"}}
        problems = command_problems({"altx", "new"}, {"keys.py": {"altx", "stray"}}, pinned, listed)
        self.assertTrue(any("accepts the command 'new'" in p for p in problems), problems)
        self.assertTrue(any("no longer accepts the command 'gone'" in p for p in problems), problems)
        self.assertTrue(any("sends the page command 'stray', which COMMAND_SENDERS" in p for p in problems), problems)
        self.assertTrue(any("lists 'old'" in p for p in problems), problems)
        self.assertTrue(any("'stray', which player.html does not accept" in p for p in problems), problems)
        self.assertEqual(command_problems({"altx"}, {"keys.py": {"altx"}}, {"altx": "k"}, {"keys.py": {"altx"}}), [])


class TestPathsOnMadeUpSources(unittest.TestCase):
    def test_python_paths(self):
        source = ('A = "/api/audio?v="\nB = "http://127.0.0.1:8791/api/alive"\nC = "/apis"\n'
                  'D = "https://api.example.com/api/x"\nE = "http://localhost:8791/"\n')
        self.assertEqual(python_paths(source), {"/api/audio": [1], "/api/alive": [2], "/": [5]})

    def test_workflow_paths(self):
        text = "run: |\n  curl http://127.0.0.1:8791/api/ping\n  curl http://127.0.0.1:8791/ -o x\n"
        self.assertEqual(workflow_paths(text), {"/api/ping": [2], "/": [3]})

    def test_path_problems(self):
        routes = {"GET /api/ping": "f", "GET /app/*": "g"}
        named = {"a.py": {"/api/ping": [1], "/app/icon.svg": [2], "/api/gone": [3, 4]}}
        self.assertEqual(path_problems(named, routes),
                         ["a.py:3, a.py:4 names the worker path /api/gone, which the worker does not serve: a handler "
                          "move dropped or renamed its route, or the path is mistyped."])


# ---- the repository ---------------------------------------------------------------------------------------------

class TestWorkerContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracked = tracked()
        cls.routes = served_routes(read(SERVER))
        cls.exe = {name: csharp_code(read(name)) for name in cls.tracked
                   if name.startswith(EXE) and name.endswith(".cs")}
        cls.production = [name for name in cls.tracked if name.endswith(".py") and not name.startswith(NOT_PRODUCTION)]

    def test_the_route_snapshot_matches_the_worker(self):
        found = {route: answer for route, answer in self.routes.items() if not is_volume(route)}
        self.assertGreater(len(found), 20, "served_routes() found almost no routes in server.py: has the route table "
                                           "changed shape?")
        problems = route_problems(found, ROUTES)
        self.assertFalse(problems, "\n".join(problems))

    def test_every_pinned_route_is_answered_by_a_function_that_exists(self):
        problems = []
        for route, answer in sorted(ROUTES.items()):
            if ".Handler." in answer:
                continue
            path, function = function_node(answer)
            if function is None:
                problems.append(f"ROUTES in {THIS} says {route} is answered by {answer}, but {path} has no top-level "
                                f"function of that name.")
        self.assertFalse(problems, "\n".join(problems))

    def test_the_exe_calls_routes_the_worker_serves(self):
        self.assertTrue(self.exe, f"no C# sources found under {EXE}")
        found = {}
        for name, code in sorted(self.exe.items()):
            for path, lines in exe_paths(code).items():
                found.setdefault(path, []).extend((name, line) for line in lines)
        self.assertIn("/api/ping", found, "exe_paths() no longer finds the exe's /api/ping: has the way the exe joins "
                                          "PlayerUrl and a path changed?")
        problems = call_problems(found, EXE_CALLS, self.routes)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_worker_sends_the_keys_the_exe_reads(self):
        found = exe_reads(self.exe)
        for route, keys in EXE_READS.items():
            self.assertTrue(found.get(route), f"EXE_READERS in {THIS} finds no key the exe reads from GET {route}: has "
                                              f"the exe's accessor changed?")
        produced = {route: answer_keys(route, self.routes) for route in EXE_READS}
        problems = read_problems(found, EXE_READS, produced)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_worker_keeps_the_update_settings_the_exe_shows(self):
        found = exe_settings(self.exe)
        self.assertTrue(found, f"SETTINGS_READERS in {THIS} finds no update setting in the exe sources")
        settings = update_answer().get("settings")
        self.assertIsInstance(settings, dict, "the /api/update answer has no settings dict")
        problems = settings_problems(found, EXE_SETTINGS, set(settings))
        self.assertFalse(problems, "\n".join(problems))

    def test_the_worker_accepts_the_actions_the_exe_sends(self):
        found = exe_sends(self.exe)
        for route in SEND_READERS:
            self.assertTrue(found.get(route), f"SEND_READERS['{route}'] in {THIS} finds no body the exe sends")
        accepted = {route: accepted_actions(self.routes[route]) for route in EXE_SENDS if route in self.routes}
        problems = send_problems(found, EXE_SENDS, accepted)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_page_accepts_every_command_the_player_sends(self):
        handled, ok = page_commands(read(PAGE))
        self.assertTrue(ok, f"{PAGE} has no function command(c): page_commands() in {THIS} cannot find the dispatcher")
        senders = {}
        for name in self.production:
            sent = python_commands(name, read(name)) - VOLUME_COMMANDS
            if sent:
                senders[name] = sent
        problems = command_problems(handled - VOLUME_COMMANDS, senders, COMMANDS, COMMAND_SENDERS)
        self.assertFalse(problems, "\n".join(problems))

    def test_every_worker_path_the_player_names_is_served(self):
        routes_by_path = {route.split(" ", 1)[1] for route in self.routes}
        named = {}
        pages = [PAGE] + [name for name in self.tracked
                          if (name.startswith("ui/") and name.endswith(".js")) or
                          (name.startswith("app/") and name.endswith(".html"))]
        for name in pages:
            named[name] = worker_paths(read(name), routes_by_path)
        for name in self.production:
            if name not in FOREIGN_API_PATHS:
                named[name] = python_paths(read(name))
        for name, code in self.exe.items():
            named[name] = exe_paths(code)
        for name in self.tracked:
            if name.startswith(".github/workflows/") and name.endswith((".yml", ".yaml")):
                named[name] = workflow_paths(read(name))
        self.assertIn("/api/cmd", named.get("desktop/windows/hotkeys/keys.py", {}),
                      "python_paths() no longer finds the /api/cmd keys.py posts to")
        self.assertIn("/api/ping", named.get(".github/workflows/windows-exe.yml", {}),
                      "workflow_paths() no longer finds the build smoke test's /api/ping")
        problems = path_problems(named, self.routes) + foreign_problems(self.production, FOREIGN_API_PATHS)
        self.assertFalse(problems, "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
