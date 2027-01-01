"""What the exe, the keys and the page rely on when they talk to the worker (#334 and #348, step 0.3 of the module
plan, #14).

The worker (server.py) answers HTTP on 127.0.0.1:8791. The programs that call it do not change together with it: an
installed exe keeps its copy of the shell until it updates itself (AGENTS.md section 4),
keys.py and the open page pick up a worker change only after it is applied, and the Windows build smoke test calls the
worker in CI. Stages 2 to 7 of the plan move each route's handler out of server.py into its module; this test makes
sure such a move cannot silently drop or rename what one of them uses.

  ROUTES           every route the worker answers, with the function that answers it. It is a snapshot: a new route,
                   a dropped one or a handler moved to another module changes it, on purpose.
  EXE_CALLS        the requests the exe sends and the page it opens in its window
  EXE_READS        the keys the exe reads from the worker's answers (and EXE_SETTINGS, the update settings); the
                   worker must send each on every successful answer
  EXE_SENDS        the "action" values the exe puts into request bodies, and EXE_BODY_KEYS, the keys of those bodies
  EXE_QUERY_KEYS   the query keys the exe puts into its requests
  UPDATE_REPLIES   the updates functions whose answer the exe keeps as its update state: each answers with status()
  COMMANDS         the commands the page accepts from GET /api/cmd, COMMAND_SENDERS, who sends them, and COMMAND_KEY,
                   the key that carries a command to the page and from keys.py
  OWNER_COMMANDS   the volume key's commands, which the worker hands to its volume owner (volume/owner.py COMMANDS,
                   server.post_cmd), and KEYS_READS, the keys of the POST /api/cmd answer that keys.py reads
  FOREIGN_API_PATHS  production Python files whose "/api/..." strings name another service's API

EXE_READERS, SETTINGS_READERS and SEND_READERS are the patterns that find the exe's reads and bodies in its C#: a new
way of reading or sending there needs its pattern. The test also checks that every worker path named by the page, the
UI blocks, app/*.html, the Electron shell (desktop/*.js), the production Python, the exe sources and the CI workflows
is a route the worker answers.

Not here, because other tests pin them: what the volume owner answers and how the keys act on each answer
(tests/volume/test_keys_contract.py, with a real owner), and that the volume routes reach the owner and carry
"volume": "owner" and "said" (tests/desktop/test_volume_routes.py); this test checks that the routes, the commands and
the keys exist on both ends. Nor are these here: the keys the page reads from the worker's answers (the page tests and
the visual tests run the page against a stand-in worker), the values the exe compares answers with, the /app/ files
(tests/desktop/test_app_window.py), and that the worker accepts the exe's posts without an Origin header
(tests/desktop/test_foreign_pages.py for /api/update, tests/desktop/test_ffmpeg_tool.py for /api/ffmpeg; the two
sign-in routes are #355).

Every reader here is static (the syntax tree of the Python sources, the text of the C#, HTML and JavaScript ones),
except two: the /api/update answer comes from calling updates.status() with no settings file, and what the exe posts to
/api/update is sent to the route's own entry, with updates' work replaced by mocks.
"""
import ast
import builtins
import importlib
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
    # the volume: the page's long poll for the volume owner's state and its report, and an older page's routes
    "GET /api/volume/state": "server.get_volume_state",
    "POST /api/volume/page": "server.post_volume_page",
    "GET /api/volume": "server.get_volume",
    "GET /api/volume-wait": "server.get_volume_wait",
    "POST /api/volume": "server.post_volume",
    "POST /api/volume-event": "server.post_volume_event",
}

# The requests the exe sends, as {"METHOD path": where and why}. The test reads which paths the exe sources name; the
# method of each is written down here. An entry stays when the exe in this repository stops using it: exes already
# installed keep calling it until they update themselves. Delete one only once the
# owner says no installed exe needs it.
EXE_CALLS = {
    "GET /": "the window opens the page (Shell.cs, PlayerUrl)",
    "GET /api/ping": "is a worker up on 8791, and is it this folder's: root and pid (Shell.cs; WorkerStart.cs)",
    "GET /api/accounts": "the tray: sign-ins, ffmpeg, the computer's load (Accounts.cs, every 30 s and on opening)",
    "GET /api/update": "the tray's update menu and tooltip (Frame.cs UpdateFeed, every 10 s; the title-bar pill before #486)",
    "POST /api/update": "check after a GitHub sign-in, the aggressive setting (Frame.cs UpdateFeed.Send; exes before #486 "
                        "also apply now and the three auto-update settings)",
    "POST /api/drive-login": "the tray's Google Drive sign-in (Shell.cs)",
    "POST /api/youtube-login": "the tray's YouTube Music sign-in through Firefox (Shell.cs)",
    "POST /api/ffmpeg": "the tray's ffmpeg choice (Shell.cs)",
    "GET /api/volume/state": "the volume strip at the bottom of the window, a long poll (VolumeStrip.cs, #425)",
}

# The keys the exe reads from the answer of each GET route; like EXE_CALLS, an entry outlives its last reader in this
# repository's exe. The worker must keep sending each of them.
EXE_READS = {
    "/api/ping": {"root", "pid"},
    "/api/accounts": {"drive", "youtube", "firefox", "ffmpeg", "ffmpeg_version", "ffmpeg_source", "cpu", "cpu_peak",
                      "ram_mib"},
    "/api/update": {"mode", "current", "latest", "behind", "subjects", "restart", "waiting", "error", "busy",
                    "boundary_at", "settings", "versions"},
    "/api/volume/state": {"token", "windowsPct", "windowsDb", "gainDb", "levelDb", "muted"},
}
# The keys of "settings" in the /api/update answer that the exe shows as menu checks and sends back in
# POST /api/update {"settings": {...}}; the worker keeps only the keys it knows (updates.save_settings).
EXE_SETTINGS = {"auto_web", "auto_core", "auto_exe", "aggressive"}

# Where the exe sources read each answer: (one file or None for every exe file, the pattern of a key read). Any
# method of Accounts or of the update feed called with one string literal counts as a read, except the ones that send
# or read a setting; a read through another variable or a new class is not seen: add its pattern here.
EXE_READERS = {
    "/api/ping": [(EXE + "Shell.cs", r'\bdata\s*\.\s*TryGetValue\(\s*"(\w+)"'),
                  (EXE + "Shell.cs", r'\bdata\s*\[\s*"(\w+)"\s*\]')],
    "/api/accounts": [(None, r'\bAccounts\s*\.\s*(?!Post\b)\w+\(\s*"(\w+)"\s*\)'),
                      (EXE + "Accounts.cs", r'\bstate\s*\[\s*"(\w+)"\s*\]')],
    "/api/update": [(None, r'\b[Ff]eed\s*\.\s*(?!Send\b|Setting\b)\w+\(\s*"(\w+)"\s*\)'),
                    (EXE + "Frame.cs", r'\bState\s*\.\s*TryGetValue\(\s*"(\w+)"'),
                    (EXE + "Frame.cs", r'\bState\s*\[\s*"(\w+)"\s*\]')],
    "/api/volume/state": [(EXE + "VolumeStrip.cs", r'\b(?:Num|Flag)\(\s*state\s*,\s*"(\w+)"\s*\)'),
                          (EXE + "VolumeStrip.cs", r'\bstate\s*\.\s*TryGetValue\(\s*"(\w+)"')],
}
SETTINGS_READERS = [r'\b[Ff]eed\s*\.\s*Setting\(\s*"(\w+)"\s*\)', r'\bAddSetting\([^;]*?,\s*"(\w+)"\s*\)\s*;']

# The "action" values the exe sends in a request body, by route; an entry outlives its last sender, as in EXE_CALLS.
EXE_SENDS = {
    "POST /api/ffmpeg": {"system", "folder", "keep"},
    "POST /api/update": {"check", "apply"},
}
# The top-level keys of the JSON bodies the exe sends, by route; the function that answers the route must read each
# (body.get("key") or body["key"]). An entry outlives its last sender, as in EXE_CALLS.
EXE_BODY_KEYS = {
    "POST /api/ffmpeg": {"action"},
    "POST /api/update": {"action", "settings"},
}
# The query keys the exe puts into a request, by route; the function that answers the route must read each from its qs
# parameter (qs.get("key") or qs["key"]). An entry outlives its last sender, as in EXE_CALLS.
EXE_QUERY_KEYS = {
    "GET /api/accounts": {"exe", "webview"},   # the exe names itself, so the load counts it and its window (#253)
}
# Where the exe sources put a query key, by route: (the file, the pattern of a key). The exe also sends queries to
# other services (Google, GitHub), so each route reads only its own file.
EXE_QUERY_READERS = {
    "GET /api/accounts": (EXE + "Accounts.cs", r'"[?&](\w+)="'),   # "api/accounts" + "?exe=" + ... + "&webview=" + ...
}

# Where the exe sources send a body: (the pattern of a call whose last group is the body's first literal, and its
# route, or None when the pattern's first group is the path). A body put together from parts
# ("{\"settings\":{\"" + key + ...) is read up to its first part.
SEND_READERS = [
    (r'\bPost\(\s*"(/?api/[\w\-/]+)"\s*,\s*("(?:[^"\\\n]|\\.)*")', None),     # Accounts.Post("api/...", "{...}")
    (r'\b[Ff]eed\s*\.\s*Send\(\s*("(?:[^"\\\n]|\\.)*")', "POST /api/update"),   # the update feed
]

# The commands the page accepts from GET /api/cmd (player.html, function command), as {command: who sends it}. Five
# have no sender in the player today; tests send four of them, and the page keeps them until an issue removes them.
COMMANDS = {
    "altx": "keys.py: a press of the skip key, as it goes down (#575); a second press within 200 ms restores the "
            "previous track (the page)",
    "altxundo": "keys.py (#575): the skip key's press turned out to be part of a shortcut; the page takes its skip "
                "back while it can",
    "skimstart": "keys.py through page_bus (#545): the skip key held 600 ms; the page skims while its window shows, "
                 "else pauses or resumes (#544)",
    "skimstop": "keys.py through page_bus (#545): the end of that press; the page stays on the track that sounds",
    "volup": "keys.py: a tap on the volume key, which the volume owner takes (OWNER_COMMANDS); the page raises when "
             "no owner runs, and when the owner hands the tap on while the page leads (volume/owner.py)",
    "pausetoggle": "keys.py: the skip key held 600 ms, for a worker older than #545; the worker (page_bus.send_held) "
                   "in place of skimstart for a page that cannot skim",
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
    "desktop/windows/hotkeys/keys.py": {"altx", "altxundo", "pausetoggle", "skimstart", "skimstop", "volup"},
    "page_bus.py": {"yield"},
    "volume/owner.py": {"volup"},
}
# The held skip key's commands (#545), page_bus.HELD. server.post_cmd hands them to page_bus.send_held, which passes
# them only to a page whose poll says it can skim (#544) and sends any other page pausetoggle in place of skimstart,
# so a page need not accept them. A page that says skim= must: COMMANDS lists them (player.html, #544).
HELD_COMMANDS = {
    "skimstart": "the skip key held 600 ms: skim through tracks while the window shows, else pause or resume",
    "skimstop": "the end of that press: stay on the track that sounds",
}
HELD_MODULE = "page_bus.py"

# The key of the GET /api/cmd answer that carries the command; the page reads it as c.cmd.
COMMAND_KEY = "cmd"

# The volume key's commands. server.post_cmd hands each command in volume/owner.py's COMMANDS to the worker's volume
# owner while one runs; the rest go to the page. Only volup is also the page's (COMMANDS): with no owner (an older
# worker) the page raises (dev/SPEC.md section 10). Since #443 the keys send no voldown or volcancel; the owner still
# takes them, from a keys.py of an older install that still lowers on a hold.
OWNER_COMMANDS = {
    "volup": "a tap of the volume key: louder",
    "voldown": "a hold of the volume key, about every 90 ms: quieter (an older keys.py only, #443)",
    "volcancel": "the end of a hold (an older keys.py only, #443)",
}
OWNER_MODULE = "volume.owner"
# The keys of the POST /api/cmd answer that keys.py reads, found by KEYS_READER: the worker or its volume owner must
# still send each one (as a dict key or a JSON key in server.py, volume/*.py or the file of the POST /api/cmd handler).
# This checks only that a key exists somewhere; tests/volume/test_keys_contract.py and
# tests/desktop/test_volume_routes.py pin which answer carries which value. An entry outlives its last reader for as
# long as an older keys.py may run.
KEYS_READS = {
    "ok": "the command was taken (server.py's default answer, the owner's answers)",
    "error": "what went wrong: no page open (409), a bad command (400), a busy owner (503)",
    "volume": '"owner": the volume owner answered, so a hold is the owner\'s to lower',
    "said": "what the owner did with a volume command; the keys' corner label comes from it",
    "steps": "how many of a hold's sets moved Windows, in the answer to volcancel (read by an older keys.py, #443)",
    "to": "what went to the page for skimstart: skimstart, pausetoggle, or None (#545); no 'to' is an older worker",
    "shown": "whether the page's window showed, as its poll last said (#545); the keys show the pause label if not",
}
KEYS_READER = r'\b(?:outcome|cancelled|answer)\s*(?:\.\s*get\(\s*|\[\s*)["\'](\w+)["\']'
KEYS = "desktop/windows/hotkeys/keys.py"

# The exe keeps the answer of POST /api/update as its update state, as it keeps that of GET /api/update: the
# functions of updates.py whose answer the function that answers POST /api/update gives back, each of which must
# answer with status() (directly or through another function of updates.py that does).
UPDATE_REPLIES = {"check": "updates.check", "apply": "updates.apply", None: "updates.status"}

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
        for arg in [*value.args, *(keyword.value for keyword in value.keywords)]:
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


HTTP_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")


# The dict methods that change a route table; reading one (.get(), .keys(), .items()) at load time is harmless.
CHANGING_METHODS = {"update", "pop", "popitem", "setdefault", "clear", "__setitem__", "__delitem__", "__ior__"}


class UnreadableRoutes(Exception):
    """The worker builds a route table in a way served_routes() cannot read, so it cannot list the routes."""


def served_routes(source, module="server"):
    """{"METHOD path": answering function} for every route the worker serves: the string keys of each <METHOD>_ROUTES
    dict (METHOD one of HTTP_METHODS) and its <METHOD>_ROUTES["/path"] = ... assignments, and the paths a request
    method (do_GET, do_POST) of a handler class compares the request's path with: == "/video" as "GET /video",
    .startswith("/app/") and a compiled pattern's .match as "GET /app/*" and "GET /ui/*", answered by that method.
    Raises UnreadableRoutes for a table it cannot read whole: a ** entry, a non-string key, a method call on it at
    load time (.update(), .pop()), a del, a |= or a <METHOD>_ROUTES that is not a dict literal."""
    tree = ast.parse(source)
    imported = imported_names(tree)
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    patterns = {}
    routes = {}

    def method_of(node):
        if isinstance(node, ast.Name) and node.id.endswith("_ROUTES") and node.id[:-len("_ROUTES")] in HTTP_METHODS:
            return node.id[:-len("_ROUTES")]
        return None

    def unreadable(node, what):
        raise UnreadableRoutes(f"{SERVER}:{node.lineno} {what}, which served_routes() in {THIS} cannot read, so the "
                               f"test cannot list the worker's routes: write the table as one dict literal with string "
                               f"keys, or teach served_routes() to read the new form.")

    for node in _module_statements(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for inner in ast.walk(node):
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                        and method_of(inner.func.value) and inner.func.attr in CHANGING_METHODS):
                    unreadable(node, f"changes {inner.func.value.id} with .{inner.func.attr}()")
        if isinstance(node, ast.Delete) and any(isinstance(t, ast.Subscript) and method_of(t.value)
                                                for t in node.targets):
            unreadable(node, "deletes an entry of a route table")
        if isinstance(node, ast.AugAssign) and method_of(node.target):
            unreadable(node, f"changes {node.target.id} with an augmented assignment")
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            node = ast.Assign(targets=[node.target], value=node.value, lineno=node.lineno)
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Subscript) and method_of(target.value):
                key = target.slice
                if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                    unreadable(node, f"adds a route to {target.value.id} under a key that is not a string literal")
                routes[f"{method_of(target.value)} {key.value}"] = answering_function(node.value, module, imported,
                                                                                    defined)
                continue
            if not isinstance(target, ast.Name):
                continue
            if method_of(target):
                if not isinstance(node.value, ast.Dict):
                    unreadable(node, f"builds {target.id} with something other than a dict literal")
                for old in [route for route in routes if route.split(" ", 1)[0] == method_of(target)]:
                    del routes[old]       # a table assigned again replaces the first one
                for key, value in zip(node.value.keys, node.value.values):
                    if key is None:
                        unreadable(node, f"spreads another table into {target.id} with **")
                    if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                        unreadable(node, f"has a key in {target.id} that is not a string literal")
                    routes[f"{method_of(target)} {key.value}"] = answering_function(value, module, imported, defined)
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


def route_problems(found, pinned):
    """found: served_routes(); pinned: ROUTES."""
    problems = []
    for route in sorted(found):
        if found[route] is None:
            problems.append(f"The worker serves {route}, but {unresolved(route, None, None)}.")
    unresolvable = {route for route, answer in found.items() if answer is None}
    found = {route: answer for route, answer in found.items() if answer is not None}
    for route in sorted(set(found) - set(pinned)):
        problems.append(f"The worker serves {route}, answered by {found[route]}, which ROUTES in {THIS} does not list: "
                        f"add '{route}': '{found[route]}'.")
    for route in sorted(set(pinned) - set(found) - unresolvable):
        problems.append(f"ROUTES in {THIS} lists {route}, but the worker no longer serves it. If a handler move "
                        f"dropped it, put it back: the exe, keys.py, the page or CI may call it (the other tests here "
                        f"check the callers they can read; a path without /api only while it is in ROUTES). If the "
                        f"worker still serves it, served_routes() in {THIS} cannot read the new code (a do_GET that "
                        f"keeps the path in a local, a pattern from another module): teach it. Delete the entry only "
                        f"if the route was retired on purpose and nothing calls it.")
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
    """(file, FunctionDef) of a "module.function" answer, for a function defined at the module's top level of a file
    of this repository; (file or None, None) when there is no such function."""
    module, _, name = (answer or "").rpartition(".")
    if not module:
        return None, None
    path = module_file(module)
    if not (ROOT / path).is_file():
        return None, None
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


def _answer_status(value):
    """The constant status of h._send(code, ...) or h._json(value, code): 200 when _json gives none, None when it is not
    a constant or the value is no such call."""
    if not (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)):
        return None
    if value.func.attr == "_send":
        code = value.args[0] if value.args else next((k.value for k in value.keywords if k.arg == "code"), None)
    elif value.func.attr == "_json":
        code = value.args[1] if len(value.args) > 1 else next((k.value for k in value.keywords if k.arg == "code"),
                                                              ast.Constant(200))
    else:
        return None
    return code.value if isinstance(code, ast.Constant) else None


def _is_error_answer(value):
    """True for h._send(code, ...) or h._json(..., code) with a constant code other than 200: an error answer, which a
    caller tells by its status, not by its keys."""
    status = _answer_status(value)
    return status is not None and status != 200


def _is_answer_statement(node):
    """True for h._json(...) or h._send(...) written as a statement: it answers, as do_GET ignores what a handler
    returns."""
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute) and node.value.func.attr in ("_json", "_send"))


def _ends(statements):
    """True when a list of statements always ends in a return, a raise or an answer, whichever branch runs."""
    if not statements:
        return False
    last = statements[-1]
    if isinstance(last, (ast.Return, ast.Raise)) or _is_answer_statement(last):
        return True
    if isinstance(last, ast.If):
        return _ends(last.body) and _ends(last.orelse)
    if isinstance(last, (ast.With, ast.AsyncWith)):
        return _ends(last.body)
    if isinstance(last, ast.Try):
        return _ends(last.finalbody) or ((_ends(last.body) or _ends(last.orelse))
                                         and all(_ends(handler.body) for handler in last.handlers))
    return False


def _falls_off(function):
    """True when a function may reach its end without a return, a raise or an answer, so it may answer nothing."""
    return not _ends(function.body)


def _answers(function):
    """(line, value) of each answer of a handler: its returns, and the h._json(...) and h._send(...) calls it makes
    as statements. A bare return after such a call in the same block is not an answer of its own; any other bare
    return answers nothing, and comes as (line, None)."""
    after_answer = set()
    for node in [function, *_own_nodes(function)]:
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list):
                answered = False
                for statement in block:
                    answered = answered or _is_answer_statement(statement)
                    if answered and isinstance(statement, ast.Return) and statement.value is None:
                        after_answer.add(id(statement))
    for node in _own_nodes(function):
        if isinstance(node, ast.Return) and id(node) not in after_answer:
            yield node.lineno, node.value
        elif _is_answer_statement(node):
            yield node.lineno, node.value


def literal_answer_keys(function):
    """(keys, [lines]) of what a function answers with: the keys that every dict literal it answers with has,
    returned, through h._json({...}) or by h._json({...}) as a statement, so a key missing on one path is missing;
    error answers (_is_error_answer) are passed over. lines are the answers that are something else, whose keys this
    reader cannot see (a bare return among them: it answers nothing; the function's own line when it has no
    successful answer to read). Whether it may end answering nothing is _falls_off()."""
    keys, unread = None, []
    for line, value in _answers(function):
        if _is_error_answer(value):
            continue
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "_json":
            value = value.args[0] if value.args else None
        if isinstance(value, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str)
                                               for k in value.keys):
            found = {k.value for k in value.keys}
            keys = found if keys is None else keys & found
        else:
            unread.append(line)
    if keys is None and not unread:
        unread.append(function.lineno)
    return keys or set(), sorted(unread)


def forwarded_answer(function, answer):
    """The "module.function" a function answers with when its only successful answer is h._json(f(...)) or f(...) of
    a function defined in its module or imported there, so a named handler or a shim reads like the lambda it
    replaces; else None."""
    module = answer.rpartition(".")[0]
    tree = ast.parse(read(module_file(module)))
    imported = imported_names(tree)
    defined = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    returns = [value for _, value in _answers(function) if not _is_error_answer(value)]
    if len(returns) != 1 or _falls_off(function):
        return None
    value = returns[0]
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "_json":
        value = value.args[0] if value.args else None
    if not isinstance(value, ast.Call):
        return None
    return _named(value.func, module, imported, defined)


def _fresh_update_state():
    """updates._state as updates.py writes it, not as earlier tests in this process left it."""
    for node in _module_statements(ast.parse(read(module_file("updates")))):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_state" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"updates.py has no _state literal any more: teach _fresh_update_state() in {THIS}")


UPDATE_STATES = ({}, {"busy": "check"}, {"error": "x"}, {"behind": 1, "waiting": True, "restart": True},
                 {"mode": "none", "error": "x"}, {"mode": "token", "latest_sha": "x"}, {"mode": "git"})


def update_answer():
    """The keys every GET /api/update answer (updates.status) carries, with no settings file and updates._state as
    updates.py writes it, idle, busy, failed, behind and in each mode (UPDATE_STATES); a dict of those keys."""
    import updates
    shared = None
    with tempfile.TemporaryDirectory(dir=CACHE) as folder:
        target = Path(folder) / "update-settings.json"
        with mock.patch.object(updates, "SETTINGS", target), \
                mock.patch.dict(updates.settings.__globals__, SETTINGS=target):
            for change in UPDATE_STATES:
                with mock.patch.dict(updates._state, {**_fresh_update_state(), **change}, clear=True):
                    answer = updates.status()
                shared = set(answer) if shared is None else shared & set(answer)
                last = answer
    return {key: last[key] for key in shared}


def volume_state_answer():
    """The keys of every GET /api/volume/state answer: the volume owner's snapshot (volume/owner.py
    VolumeOwner._publish), its dict literal `snap` and the keys it sets on it afterwards (snap['token'])."""
    import ast
    tree = ast.parse((ROOT / "volume" / "owner.py").read_text(encoding="utf-8"))
    publish = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_publish")
    keys = set()
    for node in ast.walk(publish):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "snap" for t in node.targets) \
                and isinstance(node.value, ast.Dict):
            keys |= {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                                                and t.value.id == "snap" and isinstance(t.slice, ast.Constant)
                                                for t in node.targets):
            keys |= {t.slice.value for t in node.targets if isinstance(t, ast.Subscript)}
    return keys


def answer_keys(route, routes, lambdas=None, seen=None, followed=()):
    """(keys, problem or None) of the answer of a GET route, read from the function that answers it (routes:
    served_routes()), followed through a handler that only forwards another function's answer. lambdas
    (route_lambdas()): a route answered by a lambda gives the keys of the dict literal it answers with, or is followed
    when it forwards a call, or cannot be read. /api/update is answered by calling updates.status(): its keys come
    from a dict the module keeps, which a static reader cannot follow."""
    if f"GET {route}" not in routes:
        return set(), f"the worker does not serve GET {route}"
    if seen is None and f"GET {route}" in (lambdas or {}):
        node = lambdas[f"GET {route}"]
        kind, keys = lambda_answer(node)
        if kind == "keys":
            return keys, None
        if kind == "reshaped":
            return set(), (f"the lambda at {SERVER}:{node.lineno} answers GET {route} with something other than a dict "
                           f"literal or another function's answer, so this test cannot read its keys: name a function "
                           f"that answers, or teach answer_keys() in {THIS}")
    answer = seen or routes[f"GET {route}"]
    if answer == "updates.status":
        return set(update_answer()), None
    if answer == "server.get_volume_state":     # forwards the volume owner's snapshot (owner.wait_state)
        return volume_state_answer(), None
    path, function = function_node(answer)
    if function is None:
        return set(), unresolved(f"GET {route}", answer, path)
    forwarded = forwarded_answer(function, answer)
    if (forwarded and forwarded not in (answer, *followed)
            and (forwarded == "updates.status" or function_node(forwarded)[1])):
        return answer_keys(route, routes, lambdas, forwarded, (*followed, answer))
    keys, unread = literal_answer_keys(function)
    bare = sorted(line for line, value in _answers(function) if value is None)
    if bare and len(function.args.args) >= 2:      # a handler (h, qs); a plain function's bare return is its value
        return keys, (f"{answer} ({path}) has a bare return at line(s) {', '.join(map(str, bare))} with no answer "
                      f"before it in its block, so GET {route} gets no answer there: answer before it (h._json(...)), "
                      f"or teach _answers() in {THIS} the new form")
    if unread:
        return keys, (f"{answer} ({path}) answers GET {route} with something other than a dict literal at line(s) "
                      f"{', '.join(map(str, unread))}, so this test cannot read its keys: answer with a dict literal, "
                      f"or teach answer_keys() in {THIS} to read it")
    if _falls_off(function):
        return keys, (f"{answer} ({path}) may end without answering GET {route} (after line {function.end_lineno}): "
                      f"end every path with a return or an answer, or teach _ends() in {THIS} the new form")
    return keys, None


def route_lambdas(source):
    """{"GET /path": the lambda} for each route of GET_ROUTES answered by a lambda, in its literal or as
    GET_ROUTES["/path"] = ..., read in order: a later entry or a table assigned again replaces an earlier one."""
    found = {}
    for node in _module_statements(ast.parse(source)):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        entries = []
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "GET_ROUTES" and isinstance(node.value, ast.Dict):
                found.clear()
                entries.extend(zip(node.value.keys, node.value.values))
            elif (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
                  and target.value.id == "GET_ROUTES"):
                entries.append((target.slice, node.value))
        for key, value in entries:
            if not isinstance(key, ast.Constant):
                continue
            if isinstance(value, ast.Lambda):
                found[f"GET {key.value}"] = value
            else:
                found.pop(f"GET {key.value}", None)
    return found


def lambda_answer(node):
    """What a route's lambda answers with: ("keys", {...}) for a dict literal with string keys, returned or through
    h._json(...); ("forward", None) for exactly another function's answer, f(...) or h._json(f(...)); else
    ("reshaped", None), also for a built-in such as dict(...): it may add, drop or rename keys, which this reader
    cannot see."""
    body = node.body
    if isinstance(body, ast.Call) and isinstance(body.func, ast.Attribute) and body.func.attr == "_json":
        body = body.args[0] if body.args and _answer_status(body) == 200 else None
    if isinstance(body, ast.Dict) and all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in body.keys):
        return "keys", {k.value for k in body.keys}
    if isinstance(body, ast.Call) and not (isinstance(body.func, ast.Name) and body.func.id in dir(builtins)):
        return "forward", None
    return "reshaped", None


def unresolved(route, answer, path):
    """Why the function that answers route cannot be read (answer: from served_routes(), path: from function_node())."""
    if answer is None:
        return (f"the test cannot tell which function answers {route}: name the function in the route table, wrap it "
                f"(such as in_background(module.function)) or call it from the lambda")
    if path is None:
        return f"{answer}, which answers {route}, is not a function of a file in this repository"
    return f"{answer}, which answers {route}, is not a top-level function of {path}"


def accepted_actions(answer):
    """The "action" values the function that answers a POST route accepts: the strings it compares a name `action`
    with (==, in, not in), including a tuple or set it names in another module, such as ffmpeg_tool.ACTIONS. None
    when the function cannot be read."""
    path, function = function_node(answer)
    if function is None:
        return None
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
    """{worker path: [lines]} the exe code names: an "api/..." or "/api/..." string, with or without a query (the exe
    joins it to PlayerUrl, "http://127.0.0.1:8791/"), and the path of a URL on this machine, so PlayerUrl itself is
    "/"."""
    paths = {}
    for line, value in csharp_strings(code):
        path = None
        relative = re.match(r"/?(api(?:/[\w\-.]+)*)/?(?=[?#]|\Z)", value)
        if relative:
            path = "/" + relative.group(1)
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


def exe_bodies(codes):
    """{route: [body]} of the JSON bodies, or their first literal part, the exe code sends (SEND_READERS)."""
    bodies = {}
    for pattern, route in SEND_READERS:
        for code in codes.values():
            for match in re.finditer(pattern, code):
                where = route or "POST /" + match.group(1).lstrip("/")
                bodies.setdefault(where, []).append(csharp_literal(match.groups()[-1]))
    return bodies


def exe_sends(codes):
    """{route: {action}} of the "action" values of the whole JSON bodies the exe code sends."""
    sends = {}
    for route, bodies in exe_bodies(codes).items():
        actions = sends.setdefault(route, set())
        for text in bodies:
            try:
                body = json.loads(text)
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
        at = ", ".join(f"{name}:{line}" for name, line in places)
        if path == "/api":
            problems.append(f"{at} names only the prefix \"api/\": the exe builds a worker path from parts there, "
                            f"which exe_paths() in {THIS} cannot read. Name each path as one string literal.")
        elif path not in pinned_paths:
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
                            f"list: add it, so the worker cannot stop sending it unnoticed. If that call is not a key "
                            f"read, leave its method out of the pattern in EXE_READERS.")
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
    """found: exe_sends(); pinned: EXE_SENDS; accepted: {route: actions the worker accepts, or None when the function
    that answers the route cannot be read}."""
    problems = []
    for route in sorted(set(found) | set(pinned)):
        for action in sorted(found.get(route, set()) - pinned.get(route, set())):
            problems.append(f"The exe sends {route} with action '{action}', which EXE_SENDS in {THIS} does not list: "
                            f"add it.")
        if route in accepted and accepted[route] is None:
            problems.append(f"Cannot check the actions the exe sends to {route}: the function that answers it cannot "
                            f"be read (the other tests here say why).")
            continue
        for action in sorted(pinned.get(route, set()) - (accepted.get(route) or set())):
            problems.append(f"The worker no longer accepts action '{action}' in {route}, which the exe sends "
                            f"(EXE_SENDS in {THIS}). Installed exes keep sending it until they update themselves "
                            f"({SECTION}): accept it again. If it still does, accepted_actions() in {THIS} cannot "
                            f"follow the new code (a body passed on to another function, an alias, a set built at run "
                            f"time): teach it.")
    return problems


def json_prefix_keys(text):
    """The top-level keys of a JSON object, or of the start of one (a body the exe puts together from parts)."""
    keys, depth, i = set(), 0, 0
    while i < len(text):
        char = text[i]
        if char == '"':
            j = i + 1
            while j < len(text) and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if depth == 1 and re.match(r"\s*:", text[j + 1:]):
                keys.add(text[i + 1:j])
            i = j + 1
            continue
        depth += {"{": 1, "[": 1, "}": -1, "]": -1}.get(char, 0)
        i += 1
    return keys


def exe_body_keys(codes):
    """{route: {key}} of the top-level keys of the bodies the exe code sends."""
    return {route: {key for text in bodies for key in json_prefix_keys(text)}
            for route, bodies in exe_bodies(codes).items()}


def body_keys_read(answer):
    """The keys the function that answers a POST route reads from its request body (body_keys_of()), or None when the
    function cannot be read."""
    function = function_node(answer)[1]
    return None if function is None else body_keys_of(function)


def body_keys_of(function, body=None):
    """The keys a handler (h, body) reads from its second parameter, or from the parameter named body:
    body.get("key"), body["key"], "key" in body."""
    params = [arg.arg for arg in function.args.args]
    if body is None:
        body = params[1] if len(params) > 1 else "body"
    keys = set()
    for node in _own_nodes(function):
        key = None
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == body and node.args):
            key = node.args[0]
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == body:
            key = node.slice
        elif (isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.In)
              and isinstance(node.comparators[0], ast.Name) and node.comparators[0].id == body):
            key = node.left
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def exe_query_keys(codes):
    """{route: {key}} of the query keys the exe code sends (EXE_QUERY_READERS); codes: {file: csharp_code()}."""
    return {route: set(re.findall(pattern, codes.get(name, "")))
            for route, (name, pattern) in EXE_QUERY_READERS.items()}


def query_keys_read(answer):
    """The keys the function that answers a GET route reads from its parameter qs (the parsed query), an empty set
    when it takes no qs, or None when the function cannot be read."""
    function = function_node(answer)[1]
    if function is None:
        return None
    return body_keys_of(function, "qs") if "qs" in [arg.arg for arg in function.args.args] else set()


def query_problems(found, pinned, read_keys):
    """found: exe_query_keys(); pinned: EXE_QUERY_KEYS; read_keys: {route: query_keys_read() of its answering
    function}."""
    problems = []
    for route in sorted(set(found) | set(pinned)):
        for key in sorted(found.get(route, set()) - pinned.get(route, set())):
            problems.append(f"The exe sends the query key '{key}' to {route}, which EXE_QUERY_KEYS in {THIS} does not "
                            f"list: add it.")
        if read_keys.get(route) is None:
            problems.append(f"Cannot check the query keys the exe sends to {route}: the function that answers it "
                            f"cannot be read (the other tests here say why).")
            continue
        for key in sorted(pinned.get(route, set()) - read_keys[route]):
            problems.append(f"The function that answers {route} no longer reads '{key}' from its qs parameter, which "
                            f"the exe sends (EXE_QUERY_KEYS in {THIS}). Installed exes keep sending it until they "
                            f"update themselves ({SECTION}): read it again. If it still does, body_keys_of() in {THIS} "
                            f"cannot follow the new code: teach it.")
    return problems


def body_problems(found, pinned, read_keys):
    """found: exe_body_keys(); pinned: EXE_BODY_KEYS; read_keys: {route: body_keys_read() of its answering function}."""
    problems = []
    for route in sorted(set(found) | set(pinned)):
        for key in sorted(found.get(route, set()) - pinned.get(route, set())):
            problems.append(f"The exe sends '{key}' in the body of {route}, which EXE_BODY_KEYS in {THIS} does not "
                            f"list: add it.")
        if route in read_keys and read_keys[route] is None:
            problems.append(f"Cannot check the body keys the exe sends to {route}: the function that answers it "
                            f"cannot be read (the other tests here say why).")
            continue
        for key in sorted(pinned.get(route, set()) - (read_keys.get(route) or set())):
            problems.append(f"The function that answers {route} no longer reads '{key}' from the request body, which "
                            f"the exe sends (EXE_BODY_KEYS in {THIS}). Installed exes keep sending it until they "
                            f"update themselves ({SECTION}): read it again. If it still does, body_keys_of() in {THIS} "
                            f"cannot follow the new code (a body passed on to another function, an alias): teach it.")
    return problems


def non_status_returns(answer, status="updates.status", seen=None):
    """["file:line"] of the returns of a function of updates.py that do not answer with status(), directly or through
    another function of the same module whose returns all do; ["<answer>: cannot be read"] when it cannot be read."""
    if answer == status:
        return []
    seen = (seen or set()) | {answer}
    path, function = function_node(answer)
    if function is None:
        return [f"{answer}: cannot be read"]
    module = answer.rpartition(".")[0]
    imported = imported_names(ast.parse(read(path)))
    defined = {node.name for node in ast.parse(read(path)).body if isinstance(node, ast.FunctionDef)}
    wrong = []
    for node in _own_nodes(function):
        if not isinstance(node, ast.Return):
            continue
        called = _named(node.value.func, module, imported, defined) if isinstance(node.value, ast.Call) else None
        if called == status or (called and called.startswith(module + ".") and called not in seen
                                and not non_status_returns(called, status, seen)):
            continue
        wrong.append(f"{path}:{node.lineno}")
    if _falls_off(function):
        wrong.append(f"{path}:{function.end_lineno} (it may end there without a return)")
    return sorted(wrong)


# ---- the page's commands ----------------------------------------------------------------------------------------

def js_code(source, strings=True):
    """JavaScript source with its comments, regular expression literals and (when strings is true) the contents of its
    strings and template literals blanked out, at the same offsets (newlines kept): braces inside them are not code,
    and a command commented out is not a command. A / starts a regular expression where an operand is expected."""
    out, i, n = list(source), 0, len(source)
    last = ""                          # the last character of code before i that is not a space
    word = ""                          # the word that ends at last, if last ends one
    regex_words = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
                   "instanceof", "yield", "await"}

    def blank(start, end):
        for k in range(start, min(end, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        char = source[i]
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
            i = end
        elif char == "/" and (not last or last in "(,=:[!&|?{};+-*%~^" or word in regex_words):   # not <, >: HTML
            j, in_class = i + 1, False
            while j < n and source[j] != "\n" and (in_class or source[j] != "/"):
                if source[j] == "\\":
                    j += 1
                elif source[j] == "[":
                    in_class = True
                elif source[j] == "]":
                    in_class = False
                j += 1
            blank(i, j + 1)
            i, last, word = j + 1, "x", ""
        elif char in "'\"`":
            j = i + 1
            while j < n and source[j] != char and (char == "`" or source[j] != "\n"):
                j += 2 if source[j] == "\\" else 1
            if strings:
                blank(i + 1, j)
            i, last, word = j + 1, char, ""
        else:
            if not char.isspace():
                word = word + char if (char.isalnum() or char in "_$") and (last.isalnum() or last in "_$") and word \
                    else (char if char.isalnum() or char in "_$" else "")
                last = char
            i += 1
    return "".join(out)


def page_commands(source):
    """(commands, found): the strings the page's command dispatcher (function command(c) in player.html) compares
    c.cmd with, outside comments, and whether the dispatcher was found at all."""
    code = js_code(source)
    start = re.search(r"function\s+command\s*\(\s*(\w+)\s*\)\s*\{", code)
    if not start:
        return set(), False
    depth, i = 1, start.end()
    while i < len(code) and depth:
        depth += {"{": 1, "}": -1}.get(code[i], 0)
        i += 1
    body = js_code(source, strings=False)[start.end():i]
    name = re.escape(start.group(1))
    return {m.group(2) for m in re.finditer(name + r"\." + COMMAND_KEY + r"\s*===?\s*(['\"])(\w+)\1", body)}, True


def python_commands(path, source):
    """The page commands one production Python file sends: the constant "cmd" of a dict literal (a request body for
    POST /api/cmd, as keys.py sends), a constant passed to page_bus.send() or <...>.bus.send(), and a constant put into
    a command queue (in page_bus.py, or into page_bus.commands_for(...) anywhere)."""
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
            elif node.func.attr == "put" and (path == "page_bus.py" or (
                    isinstance(node.func.value, ast.Call)
                    and (_dotted(node.func.value.func) or "").split(".")[-1] == "commands_for")):
                found.add(node.args[0].value)
    return found


def owner_commands(source, follow=True):
    """The commands volume/owner.py's COMMANDS tuple, list or set literal names (also with an annotation, or imported
    from another module of this repository by from ... import COMMANDS), or None when it cannot be read."""
    tree = ast.parse(source)
    for node in _module_statements(tree):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
            node, ast.AnnAssign) and node.value is not None else []
        if any(isinstance(t, ast.Name) and t.id == "COMMANDS" for t in targets):
            if isinstance(node.value, (ast.Tuple, ast.List, ast.Set)) and all(
                    isinstance(item, ast.Constant) and isinstance(item.value, str) for item in node.value.elts):
                return {item.value for item in node.value.elts}
            return None
    origin = imported_names(tree).get("COMMANDS", "")
    if follow and origin.endswith(".COMMANDS"):
        try:
            return owner_commands(read(module_file(origin.rpartition(".")[0])), follow=False)
        except OSError:
            return None
    return None


def hands_to_owner(answer, owner_module=OWNER_MODULE):
    """True when the function that answers POST /api/cmd names <owner_module>.COMMANDS (through the name its module
    imports the module or COMMANDS by), as server.post_cmd does to hand those commands to the volume owner."""
    path, function = function_node(answer)
    if function is None:
        return False
    imported = imported_names(ast.parse(read(path)))
    for node in _own_nodes(function):
        dotted = _dotted(node) if isinstance(node, (ast.Attribute, ast.Name)) else None
        if dotted and "." not in dotted:
            if imported.get(dotted) == owner_module + ".COMMANDS":       # from volume.owner import COMMANDS
                return True
        elif dotted:
            first, _, rest = dotted.partition(".")
            if imported.get(first, first) + "." + rest == owner_module + ".COMMANDS":
                return True
    return False


def answer_key_literals(source):
    """The string keys a Python file puts into answers: dict literal keys, x["key"] = ... assignments, and the keys of
    JSON objects written as string constants ('{"ok":true}')."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            found.update(k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
        elif isinstance(node, ast.Assign):
            found.update(t.slice.value for t in node.targets if isinstance(t, ast.Subscript)
                         and isinstance(t.slice, ast.Constant) and isinstance(t.slice.value, str))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("{"):
            try:
                value = json.loads(node.value)
            except ValueError:
                continue
            if isinstance(value, dict):
                found.update(value)
    return found


def keys_read_problems(found, pinned, sent, sources=("server.py", "volume/*.py")):
    """found: {key: [lines]} keys.py reads from POST /api/cmd answers (KEYS_READER); pinned: KEYS_READS; sent:
    answer_key_literals() of the sources: server.py, volume/*.py and the file of the function that answers
    POST /api/cmd."""
    problems = []
    for key in sorted(set(found) - set(pinned)):
        problems.append(f"{KEYS}:{found[key][0]} reads '{key}' from the answer of POST /api/cmd, which KEYS_READS in "
                        f"{THIS} does not list: add it, so the worker cannot stop sending it unnoticed. If that is not "
                        f"an answer the worker gives, leave its variable out of KEYS_READER.")
    for key in sorted(set(pinned) - set(sent)):
        problems.append(f"No answer in {', '.join(sources)} has '{key}' any more, and {KEYS} reads it from the "
                        f"answer of POST /api/cmd ({pinned[key]}): send it again. If the answer moved to another file, "
                        f"add that file to the sources in {THIS}; if it is sent in a new way, teach "
                        f"answer_key_literals().")
    return problems


def command_problems(handled, senders, pinned, pinned_senders, owner=frozenset()):
    """handled: page_commands(); senders: {file: commands} (python_commands()); pinned: COMMANDS; pinned_senders:
    COMMAND_SENDERS; owner: the commands the worker's volume owner takes instead of the page (OWNER_COMMANDS that
    volume/owner.py takes), which the page need not accept."""
    problems = []
    for command in sorted(set(handled) - set(pinned)):
        problems.append(f"{PAGE} accepts the command '{command}', which COMMANDS in {THIS} does not list: add it with "
                        f"who sends it.")
    for command in sorted(set(pinned) - set(handled)):
        problems.append(f"{PAGE} no longer accepts the command '{command}' (COMMANDS in {THIS}: {pinned[command]}). If "
                        f"a sender still sends it, the page now ignores it silently: handle it again. If nothing sends "
                        f"it any more, delete its entry. If the page still handles it, page_commands() in {THIS} "
                        f"cannot read the new dispatcher: teach it.")
    for name in sorted(set(senders) | set(pinned_senders)):
        sent, listed = senders.get(name, set()), pinned_senders.get(name, set())
        for command in sorted(sent - listed):
            problems.append(f"{name} sends the page command '{command}', which COMMAND_SENDERS['{name}'] in {THIS} "
                            f"does not list: add it, and to COMMANDS if it is new.")
        for command in sorted(listed - sent):
            problems.append(f"COMMAND_SENDERS['{name}'] in {THIS} lists '{command}', but {name} no longer sends it: "
                            f"delete it there, and say in COMMANDS who sends it now. If {name} still sends it (through "
                            f"a helper, say), python_commands() in {THIS} cannot read the new form: teach it instead.")
        for command in sorted(sent - set(handled) - set(owner)):
            problems.append(f"{name} sends the page command '{command}', which {PAGE} does not accept: the page "
                            f"ignores it silently. Handle it in function command(c), or stop sending it.")
    return problems


# ---- every worker path the player names -------------------------------------------------------------------------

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
            at = ", ".join(f"{name}:{line}" for line in lines)
            if path == "/api":
                problems.append(f"{at} names only the prefix \"api/\": a worker path built from parts there cannot be "
                                f"checked. Name each path as one string literal.")
            elif not served_path(path, routes):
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
        unresolved_route = route_problems({"GET /a": None}, {"GET /a": "m.f"})
        self.assertEqual(len(unresolved_route), 1, unresolved_route)
        self.assertIn("cannot tell which function answers GET /a", unresolved_route[0])

    def test_only_method_tables_are_read_and_added_entries_count(self):
        source = ('import player\nAUDIO_ROUTES = {"/api/x": player.x}\nGET_ROUTES = {"/api/y": player.y}\n'
                  'GET_ROUTES["/api/z"] = player.z\n')
        self.assertEqual(served_routes(source), {"GET /api/y": "player.y", "GET /api/z": "player.z"})

    def test_an_annotated_table_and_a_keyword_wrapper_are_read(self):
        source = 'import player\nPOST_ROUTES: dict = {"/api/rate": in_background(target=player.on_rate)}\n'
        self.assertEqual(served_routes(source), {"POST /api/rate": "player.on_rate"})

    def test_a_table_it_cannot_read_whole_is_reported(self):
        for source, said in (('A = {}\nGET_ROUTES = {**A, "/api/y": f}\n', "spreads another table"),
                             ('GET_ROUTES = {}\nGET_ROUTES.update(A)\n', ".update()"),
                             ('GET_ROUTES = {}\nGET_ROUTES |= A\n', "augmented assignment"),
                             ('GET_ROUTES = dict(A)\n', "other than a dict literal"),
                             ('K = "/api/k"\nGET_ROUTES = {K: f}\n', "not a string literal")):
            with self.assertRaises(UnreadableRoutes) as caught:
                served_routes(source)
            self.assertIn(said, str(caught.exception))
            self.assertIn("teach served_routes()", str(caught.exception))

    def test_an_answer_it_cannot_read_says_why(self):
        self.assertEqual(function_node(None), (None, None))
        self.assertEqual(function_node("updates"), (None, None))
        self.assertEqual(function_node("threading.Thread"), (None, None))
        self.assertIsNone(accepted_actions("updates"))
        self.assertIsNone(body_keys_read(None))
        keys, problem = answer_keys("/api/odd", served_routes(self.SOURCE))
        self.assertIn("cannot tell which function answers GET /api/odd", problem)
        self.assertEqual(answer_keys("/api/gone", {})[1], "the worker does not serve GET /api/gone")

    def test_the_owners_commands_are_read_from_its_literal(self):
        self.assertEqual(owner_commands('COMMANDS = ("volup", "voldown")\n'), {"volup", "voldown"})
        self.assertIsNone(owner_commands('COMMANDS = make()\n'))
        self.assertEqual(owner_commands('COMMANDS: tuple = ("volup",)\n'), {"volup"})
        with mock.patch(f"{__name__}.module_file", return_value="volume/commands.py"), \
                mock.patch(f"{__name__}.read", return_value='COMMANDS = ("volup", "voldown")\n'):
            self.assertEqual(owner_commands('from volume.commands import COMMANDS\n'), {"volup", "voldown"})
        lines = 'a = outcome.get("said")\nb = cancelled["steps"]\nc = answer.get(\'ok\')\nd = other.get("x")\n'
        self.assertEqual(re.findall(KEYS_READER, lines), ["said", "steps", "ok"])

    def test_a_deleted_or_popped_route_cannot_be_read(self):
        for change in ('del GET_ROUTES["/a"]\n', '_gone = GET_ROUTES.pop("/a")\n'):
            with self.subTest(change=change), self.assertRaises(UnreadableRoutes):
                served_routes('GET_ROUTES = {"/a": f}\n' + change)

    def test_reading_a_table_is_harmless_and_a_table_assigned_again_replaces_it(self):
        source = 'GET_ROUTES = {"/a": f}\nTIMED = {p for p in GET_ROUTES.keys()}\nassert GET_ROUTES.get("/a")\n'
        self.assertEqual(set(served_routes(source)), {"GET /a"})
        self.assertEqual(set(served_routes('GET_ROUTES = {"/a": f}\nGET_ROUTES = {"/b": f}\n')), {"GET /b"})


class TestAnswersOnMadeUpFunctions(unittest.TestCase):
    def function(self, source):
        return ast.parse(source).body[0]

    def test_dict_literals_returned_directly_or_through_json_are_read(self):
        f = self.function('def f(h):\n    if h:\n        return h._json({"a": 1, "b": 2})\n    return {"a": 3}\n')
        self.assertEqual(literal_answer_keys(f), ({"a"}, []))

    def test_a_key_missing_on_one_path_is_missing_but_error_answers_do_not_count(self):
        f = self.function('def f(h, x):\n    if x == 1:\n        return h._send(400, "{}")\n    if x == 2:\n'
                          '        return h._json({"error": "no"}, 409)\n    if x == 3:\n'
                          '        return {"drive": "reconnecting"}\n'
                          '    return h._json({"drive": "ok", "cpu": 1}, 200)\n')
        self.assertEqual(literal_answer_keys(f), ({"drive"}, []))

    def test_a_return_inside_a_nested_function_is_not_the_answer(self):
        f = self.function('def f():\n    def whole(v):\n        return round(v)\n    return {"cpu": whole(1)}\n')
        self.assertEqual(literal_answer_keys(f), ({"cpu"}, []))

    def test_an_answer_that_is_not_a_dict_literal_is_reported(self):
        f = self.function('def f():\n    out = {}\n    return out\n')
        self.assertEqual(literal_answer_keys(f), (set(), [3]))

    def test_a_send_with_200_is_an_answer_not_an_error(self):
        f = self.function('def f(h, x):\n    if x:\n        return h._send(200, "{}")\n'
                          '    return h._json({"root": 1})\n')
        self.assertEqual(literal_answer_keys(f), ({"root"}, [3]))
        g = self.function('def g(h):\n    h._json({"root": 1})\n')
        self.assertEqual(literal_answer_keys(g), ({"root"}, []))

    def test_what_a_route_lambda_answers_with(self):
        source = ('GET_ROUTES = {\n    "/a": lambda h, qs: h._json(states()),\n    "/b": lambda h, qs: states(),\n'
                  '    "/c": lambda h, qs: h._json({k: v for k, v in states().items() if k}),\n'
                  '    "/d": lambda h, qs: h._json(states(), 500),\n'
                  '    "/e": lambda h, qs: h._json(states(), 200),\n'
                  '    "/g": lambda h, qs: h._json({"cmd": poll(qs)}),\n}\n'
                  'GET_ROUTES["/f"] = lambda h, qs: h._json({k: 1 for k in states()})\n'
                  'GET_ROUTES["/h"] = lambda h, qs: h._json(dict(command=poll()))\n')
        found = {route: lambda_answer(node) for route, node in route_lambdas(source).items()}
        self.assertEqual(found, {"GET /a": ("forward", None), "GET /b": ("forward", None),
                                 "GET /c": ("reshaped", None), "GET /d": ("reshaped", None),
                                 "GET /e": ("forward", None), "GET /g": ("keys", {"cmd"}),
                                 "GET /f": ("reshaped", None), "GET /h": ("reshaped", None)})
        later = route_lambdas('GET_ROUTES = {"/a": lambda h, qs: h._json({"a": 1})}\nGET_ROUTES["/a"] = handler\n')
        self.assertEqual(later, {})
        routes = served_routes(source)
        self.assertEqual(answer_keys("/g", routes, route_lambdas(source)), ({"cmd"}, None))
        self.assertIn("the lambda at", answer_keys("/c", routes, route_lambdas(source))[1])

    def test_an_answer_made_without_return_counts_and_a_bare_return_answers_nothing(self):
        f = self.function('def f(h, x):\n    if x:\n        h._json({"ok": 1})\n        return\n'
                          '    return h._json({"ok": 1, "root": 2})\n')
        self.assertEqual(literal_answer_keys(f), ({"ok"}, []))
        g = self.function('def g(h, x):\n    if x == 1:\n        return h._send(400, "{}")\n    if x:\n'
                          '        return\n    return h._json({"root": 2})\n')
        self.assertEqual(literal_answer_keys(g), ({"root"}, [5]))
        self.assertIn((5, None), list(_answers(g)))
        with mock.patch(f"{__name__}.function_node", return_value=("server.py", self.function(
                'def states():\n    if x:\n        return\n    return {"drive": 1}\n'))):
            _, problem = answer_keys("/s", {"GET /s": "server.states"})
        self.assertIn("other than a dict literal at line(s) 3", problem)
        logged = self.function('def f(h, x):\n    if x:\n        h._json({"ok": 1})\n        log("x")\n'
                               '        return\n    return h._json({"ok": 1})\n')
        self.assertEqual(literal_answer_keys(logged), ({"ok"}, []))

    def test_a_function_falls_off_only_when_some_path_reaches_its_end(self):
        ends = ['def f(h):\n    return 1\n', 'def f(h):\n    h._json({})\n',
                'def f(h, x):\n    if x:\n        return 1\n    else:\n        raise ValueError\n',
                'def f(h):\n    try:\n        return 1\n    except OSError:\n        return 2\n',
                'def f(h):\n    with lock:\n        return 1\n']
        falls = ['def f(h, x):\n    if x:\n        return 1\n',
                 'def f(h):\n    try:\n        return 1\n    except OSError:\n        pass\n',
                 'def f(h):\n    x = 1\n']
        for source in ends:
            with self.subTest(source=source):
                self.assertFalse(_falls_off(self.function(source)))
        for source in falls:
            with self.subTest(source=source):
                self.assertTrue(_falls_off(self.function(source)))

    def test_a_named_handler_or_a_shim_that_forwards_is_followed(self):
        f = ast.parse('def handler(h, qs):\n    return h._json(states())\n').body[0]
        shim = ast.parse('def states():\n    return _states()\n').body[0]
        with mock.patch(f"{__name__}.read", return_value="def handler(h, qs): pass\ndef states(): pass\n"
                                                         "def _states(): pass\n"), \
                mock.patch(f"{__name__}.module_file", return_value="server.py"):
            self.assertEqual(forwarded_answer(f, "server.handler"), "server.states")
            self.assertEqual(forwarded_answer(shim, "server.states"), "server._states")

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
    var slash = web.DownloadString(Program.PlayerUrl.TrimEnd('/') + "/api/slash");
    var query = web.DownloadString(Program.PlayerUrl + "api/query?x=1");
    Accounts.Post("/api/youtube-login", "{\"browser\":\"firefox\"}"); int gpu = Accounts.Number("gpu");
'''

    def setUp(self):
        self.code = csharp_code(self.CS)

    def test_comments_are_blanked_and_lines_kept(self):
        self.assertNotIn("api/old", self.code)
        self.assertNotIn("api/also-old", self.code)
        self.assertEqual(self.code.count("\n"), self.CS.count("\n"))

    def test_the_paths_the_exe_names(self):
        paths = exe_paths(self.code)
        self.assertEqual(set(paths), {"/", "/api/accounts", "/api/ffmpeg", "/api/drive-login", "/api/slash",
                                      "/api/query", "/api/youtube-login"})
        self.assertEqual(paths["/api/accounts"], [5])
        self.assertEqual(exe_paths('a = "apis"; b = "api.github.com"; c = "/apix/y";'), {})

    def test_the_keys_the_exe_reads(self):
        reads = exe_reads({EXE + "Shell.cs": self.code, EXE + "Frame.cs": 'State.TryGetValue("settings", out all)'})
        self.assertEqual(reads["/api/accounts"], {"drive", "gpu"})
        self.assertEqual(reads["/api/ping"], {"root"})
        self.assertEqual(reads["/api/update"], {"behind", "mode", "subjects", "settings"})

    def test_the_query_keys_the_exe_sends(self):
        code = csharp_code('var u = PlayerUrl + "api/accounts" + "?exe=" + id + "&webview=" + folder; // "&old="\n'
                           'var g = "https://accounts.google.com/x?service=youtube&continue=y";')
        self.assertEqual(exe_query_keys({EXE + "Accounts.cs": code}), {"GET /api/accounts": {"exe", "webview"}})
        self.assertEqual(exe_query_keys({EXE + "Shell.cs": code}), {"GET /api/accounts": set()})

    def test_query_problems_name_an_unlisted_key_and_one_the_worker_stopped_reading(self):
        function = ast.parse('def states(qs=None):\n    return qs.get("exe"), (qs.get("other") or [""])[0]\n').body[0]
        self.assertEqual(body_keys_of(function, "qs"), {"exe", "other"})
        problems = query_problems({"GET /a": {"exe", "new"}}, {"GET /a": {"exe", "webview"}},
                                  {"GET /a": body_keys_of(function, "qs")})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("'new'", problems[0])
        self.assertIn("'webview'", problems[1])
        self.assertEqual(query_problems({}, {"GET /a": {"exe"}}, {"GET /a": None})[0][:40],
                         "Cannot check the query keys the exe send")
        self.assertEqual(query_problems({"GET /a": {"exe"}}, {"GET /a": {"exe"}}, {"GET /a": {"exe"}}), [])

    def test_the_ping_reader_reads_only_the_shell(self):
        self.assertEqual(exe_reads({EXE + "Other.cs": self.code})["/api/ping"], set())

    def test_the_settings_and_actions_the_exe_sends(self):
        codes = {EXE + "Frame.cs": self.code}
        self.assertEqual(exe_settings(codes), {"auto_exe", "auto_web"})
        self.assertEqual(exe_sends(codes), {"POST /api/ffmpeg": {"keep"}, "POST /api/update": {"check"},
                                            "POST /api/youtube-login": set()})

    def test_the_body_keys_the_exe_sends(self):
        self.assertEqual(exe_body_keys({EXE + "Frame.cs": self.code}),
                         {"POST /api/ffmpeg": {"action"}, "POST /api/update": {"action", "settings"},
                          "POST /api/youtube-login": {"browser"}})
        self.assertEqual(json_prefix_keys('{"a": 1, "b": {"c": [2, {"d": 3}]}, "e": "x:y"}'), {"a", "b", "e"})
        self.assertEqual(json_prefix_keys('{"settings":{"'), {"settings"})

    def test_the_body_keys_a_handler_reads(self):
        f = ast.parse('def post(h, data):\n    a = data.get("action")\n    if "settings" in data:\n'
                      '        save(data["settings"])\n    other.get("not")\n    def inner(body):\n'
                      '        return body.get("nested")\n').body[0]
        self.assertEqual(body_keys_of(f), {"action", "settings"})

    def test_body_problems(self):
        problems = body_problems({"POST /r": {"a", "new"}}, {"POST /r": {"a", "gone"}}, {"POST /r": {"a"}})
        self.assertTrue(any("sends 'new' in the body" in p and "add it" in p for p in problems), problems)
        self.assertTrue(any("no longer reads 'gone'" in p and "read it again" in p for p in problems), problems)
        self.assertEqual(len(problems), 2)
        unreadable = body_problems({}, {"POST /r": {"a"}}, {"POST /r": None})
        self.assertEqual(len(unreadable), 1)
        self.assertIn("Cannot check", unreadable[0])

    def test_call_problems(self):
        routes = {"GET /api/ping": "server.get_ping"}
        found = {"/api/ping": [("Shell.cs", 1)], "/api/new": [("Shell.cs", 2)]}
        problems = call_problems(found, {"GET /api/ping": "why", "POST /api/gone": "why"}, routes)
        self.assertTrue(any("Shell.cs:2 names the worker path /api/new" in p for p in problems), problems)
        self.assertTrue(any("calls POST /api/gone" in p and "serve it again" in p for p in problems), problems)
        self.assertEqual(len(problems), 2)
        built = call_problems({"/api": [("Accounts.cs", 9)]}, {}, routes)
        self.assertEqual(len(built), 1)
        self.assertIn("names only the prefix", built[0])

    def test_send_problems(self):
        problems = send_problems({"POST /r": {"a", "b"}}, {"POST /r": {"a", "c"}}, {"POST /r": {"a"}})
        self.assertTrue(any("action 'b'" in p and "add it" in p for p in problems), problems)
        self.assertTrue(any("no longer accepts action 'c'" in p for p in problems), problems)
        unreadable = send_problems({}, {"POST /r": {"a"}}, {"POST /r": None})
        self.assertEqual(len(unreadable), 1)
        self.assertIn("Cannot check", unreadable[0])


class TestCommandsOnMadeUpSources(unittest.TestCase):
    PAGE = '''
function other(c){ if(c.cmd==='notmine')x() }
const noTicks = s => String(s).replace(/`/g, '');
function command(c){
  if(c.cmd==='pause')emergencyPause(); else if(c.cmd === "next"){ nextTrack('}') }   // a } in a comment
  /* and { here */ show(`${'}'} done`)  /* else if(c.cmd==='altx') altx(); */
  if(c.cmd==='reload'&&!emergencyPaused)location.reload()
}
function after(c){ if(c.cmd==='later')y() }
'''

    def test_a_volume_command_the_owner_takes_need_not_reach_the_page(self):
        senders = {"keys.py": {"volup", "voldown"}}
        problems = command_problems({"volup"}, senders, {"volup": "keys"}, {"keys.py": {"volup", "voldown"}},
                                    {"volup", "voldown"})
        self.assertEqual(problems, [])
        problems = command_problems({"volup"}, senders, {"volup": "keys"}, {"keys.py": {"volup", "voldown"}})
        self.assertTrue(any("'voldown'" in p and "does not accept" in p for p in problems), problems)

    def test_the_owners_hand_over_is_read_through_the_import(self):
        source = ('from volume import owner as vo\n'
                  'def post_cmd(h, body):\n    if body.get("cmd") in vo.COMMANDS:\n        return 1\n'
                  'def other(h, body):\n    return COMMANDS\n')
        by_name = 'from volume.owner import COMMANDS as TAKEN\ndef post_cmd(h, body):\n    return body in TAKEN\n'
        with mock.patch(f"{__name__}.read", return_value=by_name), \
                mock.patch(f"{__name__}.function_node", return_value=("server.py", ast.parse(by_name).body[1])):
            self.assertTrue(hands_to_owner("server.post_cmd"))
        tree = ast.parse(source)
        for name, expected in (("post_cmd", True), ("other", False)):
            function = next(node for node in tree.body if getattr(node, "name", "") == name)
            with self.subTest(name=name), mock.patch(f"{__name__}.read", return_value=source), \
                    mock.patch(f"{__name__}.function_node", return_value=("server.py", function)):
                self.assertEqual(hands_to_owner(f"server.{name}"), expected)

    def test_the_keys_keys_py_reads_must_be_sent(self):
        sent = answer_key_literals('A = {"said": 1}\nanswer["steps"] = 2\nB = \'{"ok":true}\'\n')
        self.assertEqual(sent, {"said", "steps", "ok"})
        problems = keys_read_problems({"said": [3], "new": [9]}, {"said": "x", "gone": "y"}, sent)
        self.assertTrue(any(":9 reads 'new'" in p for p in problems), problems)
        self.assertTrue(any("'gone'" in p and "send it again" in p for p in problems), problems)
        self.assertEqual(keys_read_problems({"said": [3]}, {"said": "x", "steps": "y"}, sent), [])

    def test_the_dispatcher_and_only_the_dispatcher_is_read(self):
        self.assertEqual(page_commands(self.PAGE), ({"pause", "next", "reload"}, True))

    def test_code_keeps_its_offsets_and_loses_strings_and_comments(self):
        code = js_code(self.PAGE)
        self.assertEqual(len(code), len(self.PAGE))
        self.assertEqual(code.count("\n"), self.PAGE.count("\n"))
        self.assertNotIn("a } in a comment", code)
        self.assertNotIn("'}'", code)

    def test_a_page_without_the_dispatcher_says_so(self):
        self.assertEqual(page_commands("function commands(c){}"), (set(), False))

    def test_python_senders(self):
        keys = 'def f(self):\n    self.send({"cmd": "altx"})\n    self.send({"cmd": x})\n    post({"other": "y"})\n'
        self.assertEqual(python_commands("keys.py", keys), {"altx"})
        bus = 'def f(q):\n    q.put("yield")\n'
        self.assertEqual(python_commands("page_bus.py", bus), {"yield"})
        self.assertEqual(python_commands("other.py", bus), set())
        self.assertEqual(python_commands("other.py", 'def f():\n    page_bus.commands_for("x").put("reload")\n'),
                         {"reload"})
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
    longMessage = False                # the problems, once, not their list's repr before them
    @classmethod
    def setUpClass(cls):
        cls.tracked = tracked()
        cls.routes = served_routes(read(SERVER))
        cls.exe = {name: csharp_code(read(name)) for name in cls.tracked
                   if name.startswith(EXE) and name.endswith(".cs")}
        cls.production = [name for name in cls.tracked if name.endswith(".py") and not name.startswith(NOT_PRODUCTION)]

    def test_the_route_snapshot_matches_the_worker(self):
        found = dict(self.routes)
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
        lambdas = route_lambdas(read(SERVER))
        produced = {route: answer_keys(route, self.routes, lambdas) for route in EXE_READS}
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
        for route in EXE_SENDS:
            self.assertTrue(found.get(route), f"SEND_READERS in {THIS} finds no action the exe sends to {route}: has "
                                              f"the way the exe sends a body changed?")
        accepted = {route: accepted_actions(self.routes[route]) for route in EXE_SENDS if route in self.routes}
        problems = send_problems(found, EXE_SENDS, accepted)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_worker_reads_the_body_keys_the_exe_sends(self):
        found = exe_body_keys(self.exe)
        for route in EXE_SENDS:
            self.assertTrue(found.get(route), f"SEND_READERS in {THIS} finds no body the exe sends to {route}: has "
                                              f"the way the exe sends a body changed?")
        read_keys = {route: body_keys_read(self.routes.get(route)) for route in EXE_BODY_KEYS}
        problems = body_problems(found, EXE_BODY_KEYS, read_keys)
        self.assertFalse(problems, "\n".join(problems))

    def test_the_worker_reads_the_query_keys_the_exe_sends(self):
        found = exe_query_keys(self.exe)
        for route in EXE_QUERY_KEYS:
            self.assertTrue(found.get(route), f"EXE_QUERY_READERS in {THIS} finds no query key the exe sends to "
                                              f"{route}: has the way the exe builds the query changed?")
        read_keys = {route: query_keys_read(self.routes.get(route)) for route in EXE_QUERY_KEYS}
        problems = query_problems(found, EXE_QUERY_KEYS, read_keys)
        self.assertFalse(problems, "\n".join(problems))

    def test_what_the_exe_posts_to_update_reaches_updates(self):
        # The exe's three menu checks post {"settings": {key: bool}}, its menu items {"action": ...}, with no Origin
        # header (WebClient). The route table's own entry is called, as do_POST calls it. The settings go to a file in a
        # temporary folder (also where the functions that read and write them live), updates._state starts as
        # updates.py writes it and is put back, nothing is logged, and updates' work (git, the GitHub API, writing
        # files, restarting) is replaced by mocks that fail the test even when a refactor calls updates by name.
        import updates
        table = getattr(importlib.import_module(SERVER[:-len(".py")]), "POST_ROUTES", {})
        route = table.get("/api/update")
        self.assertTrue(callable(route), f"{SERVER} POST_ROUTES has no entry for /api/update that this test can call")

        class Exe:
            headers = {}

            def _json(self, value, code=200, *rest, **options):
                self.answer = (code, value)

            def _send(self, code, body, *rest, **options):
                try:
                    self.answer = (code, json.loads(body))
                except (TypeError, ValueError):
                    self.answer = (code, body)

        def post(body):
            exe = Exe()
            if route(exe, body) is None and not hasattr(exe, "answer"):
                return 200, {"ok": True}           # what do_POST answers for a handler that answers nothing
            return exe.answer

        def real_work(name):
            def refuse(*args, **kwargs):
                raise AssertionError(f"POST /api/update reached updates.{name}, updates' real work: the function that "
                                     f"answers it calls updates by a name this test cannot replace (such as from "
                                     f"updates import check). Call it as updates.<function>(), or teach {THIS}.")
            return refuse

        replies = {action: {"from": function} for action, function in UPDATE_REPLIES.items()}
        by_name = (f"If it does, it calls updates by a name this test cannot replace (such as from updates import "
                   f"status at the top of a module): call updates.<function>(), or teach {THIS}.")
        leaves = [name for name in ("git", "api", "check_git", "apply_git", "check_token", "apply_token", "write_tree",
                                    "apply_now", "restart_worker", "sync_packages") if hasattr(updates, name)]
        with tempfile.TemporaryDirectory(dir=CACHE) as folder, \
                mock.patch.object(updates, "SETTINGS", Path(folder) / "update-settings.json"), \
                mock.patch.dict(updates.settings.__globals__, SETTINGS=Path(folder) / "update-settings.json"), \
                mock.patch.dict(updates.save_settings.__globals__, SETTINGS=Path(folder) / "update-settings.json"), \
                mock.patch.dict(updates._state, _fresh_update_state(), clear=True), \
                mock.patch.object(updates, "_log"), \
                mock.patch.multiple(updates, **{name: real_work(name) for name in leaves}), \
                mock.patch.object(updates, "auto"), \
                mock.patch.object(updates, "check", return_value=replies["check"]), \
                mock.patch.object(updates, "apply", return_value=replies["apply"]), \
                mock.patch.object(updates, "status", return_value=replies[None]):
            for key in sorted(EXE_SETTINGS):
                wanted = not updates.DEFAULTS.get(key, False)
                answer = post({"settings": {key: wanted}})
                self.assertEqual(updates.settings().get(key), wanted,
                                 f"POST /api/update {{settings: {{{key}: {str(wanted).lower()}}}}}, which the exe's "
                                 f"auto-update menu check sends, no longer changes the setting: the check would do "
                                 f"nothing.")
                self.assertEqual(answer, (200, replies[None]),
                                 f"POST /api/update {{settings: ...}} must answer with updates.status(): the exe keeps "
                                 f"the answer as its update state, and its menu reads the settings from it. {by_name}")
            self.assertEqual(set(UPDATE_REPLIES) - {None}, EXE_SENDS["POST /api/update"],
                             f"UPDATE_REPLIES in {THIS} names an action EXE_SENDS does not, or misses one")
            for action in sorted(EXE_SENDS["POST /api/update"]):
                self.assertEqual(post({"action": action}), (200, replies[action]),
                                 f"POST /api/update {{action: {action}}}, which the exe's menu sends, must answer with "
                                 f"{UPDATE_REPLIES[action]}(). {by_name}")

    def test_the_exe_gets_its_update_state_back_from_post_update(self):
        problems = []
        for action, function in sorted(UPDATE_REPLIES.items(), key=str):
            for place in non_status_returns(function):
                problems.append(f"{place}: {function} answers with something other than status(), but the exe keeps "
                                f"the answer of POST /api/update {{action: {action}}} as its update state (Frame.cs "
                                f"UpdateFeed), and its menu reads the settings from it: answer with status(). If it "
                                f"does (through a local, say), teach non_status_returns() in {THIS}.")
        self.assertFalse(problems, "\n".join(problems))

    def test_the_page_accepts_every_command_the_player_sends(self):
        handled, ok = page_commands(read(PAGE))
        self.assertTrue(ok, f"{PAGE} has no function command(c): page_commands() in {THIS} cannot find the dispatcher")
        self.assertTrue(handled, f"{PAGE} has function command(c), but page_commands() in {THIS} finds no command in "
                                 f"it: teach it the dispatcher's new form.")
        keys, problem = answer_keys("/api/cmd", self.routes, route_lambdas(read(SERVER)))
        self.assertIsNone(problem, problem)
        self.assertIn(COMMAND_KEY, keys, f"The worker's answer to GET /api/cmd no longer carries the command under "
                                         f"'{COMMAND_KEY}', which the page reads as c.{COMMAND_KEY}: every key "
                                         f"command would be dropped silently.")
        read_keys = body_keys_read(self.routes.get("POST /api/cmd"))
        self.assertIn(COMMAND_KEY, read_keys or set(),
                      f"The function that answers POST /api/cmd no longer reads '{COMMAND_KEY}' from the body keys.py "
                      f"posts ({{\"{COMMAND_KEY}\": ...}}), or body_keys_of() in {THIS} cannot follow it.")
        senders = {}
        for name in self.production:
            sent = python_commands(name, read(name))
            if sent:
                senders[name] = sent
        taken = owner_commands(read(module_file(OWNER_MODULE)))
        if taken is None:                  # the owner test reports it; here the pinned commands stand in
            taken = set(OWNER_COMMANDS)
        problems = command_problems(handled, senders, COMMANDS, COMMAND_SENDERS,
                                    (taken & set(OWNER_COMMANDS)) | self.held_commands())
        self.assertFalse(problems, "\n".join(problems))

    def held_commands(self):
        """page_bus.HELD, as a literal tuple of strings there; the page need not accept these (HELD_COMMANDS)."""
        for node in ast.walk(ast.parse(read(HELD_MODULE))):
            if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "HELD" for t in node.targets)
                    and isinstance(node.value, (ast.Tuple, ast.Set, ast.List))):
                return {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
        return set()

    def test_the_held_skip_keys_commands_go_through_page_bus(self):
        """#545: skimstart and skimstop reach only a page that can skim; any other page gets a pause. Should
        page_bus.HELD change or post_cmd stop handing them to send_held, a page that cannot skim would get commands
        it ignores, and the held skip key would do nothing."""
        self.assertEqual(self.held_commands(), set(HELD_COMMANDS),
                         f"page_bus.HELD differs from HELD_COMMANDS in {THIS}: say there what each one does")
        source = read(SERVER)
        handler = next((ast.get_source_segment(source, node) for node in ast.walk(ast.parse(source))
                        if isinstance(node, ast.FunctionDef) and node.name == "post_cmd"), "")
        self.assertIn("page_bus.send_held(", handler,
                      "server.post_cmd no longer hands the held skip key's commands to page_bus.send_held")

    def test_the_worker_hands_the_volume_keys_commands_to_its_owner(self):
        taken = owner_commands(read(module_file(OWNER_MODULE)))
        self.assertIsNotNone(taken, f"{module_file(OWNER_MODULE)} has no COMMANDS literal any more: "
                                    f"owner_commands() in {THIS} cannot tell which commands the volume owner "
                                    f"takes. If COMMANDS moved, import it back into {module_file(OWNER_MODULE)} "
                                    f"absolutely (from volume.<module> import COMMANDS), or teach owner_commands() "
                                    f"the new form.")
        problems = [f"The volume owner ({OWNER_MODULE}.COMMANDS) no longer takes '{command}' ({why}), which keys.py "
                    f"sends: the worker would hand it to the page, which ignores it. Take it again, or say in "
                    f"OWNER_COMMANDS in {THIS} who answers it now."
                    for command, why in sorted(OWNER_COMMANDS.items()) if command not in taken]
        problems += [f"{OWNER_MODULE}.COMMANDS has '{command}', which OWNER_COMMANDS in {THIS} does not list: add it "
                     f"with what it does, and to COMMAND_SENDERS once something sends it."
                     for command in sorted(taken - set(OWNER_COMMANDS))]
        if not hands_to_owner(self.routes.get("POST /api/cmd")):
            problems.append(f"The function that answers POST /api/cmd ({self.routes.get('POST /api/cmd')}) no longer "
                            f"names {OWNER_MODULE}.COMMANDS, so the volume key's commands may not reach the volume "
                            f"owner. Hand them over again, or teach hands_to_owner() in {THIS} the new form.")
        if problems:
            self.fail("\n".join(problems))

    def test_the_worker_sends_the_keys_that_keys_py_reads(self):
        found = {}
        for line, text in enumerate(read(KEYS).splitlines(), 1):
            for key in re.findall(KEYS_READER, text):
                found.setdefault(key, []).append(line)
        self.assertIn("said", found, f"KEYS_READER in {THIS} finds no key keys.py reads from its answers: has the way "
                                     f"it reads them changed?")
        handler_file = function_node(self.routes.get("POST /api/cmd") or "")[0]
        sources = sorted({SERVER, *(name for name in self.tracked if re.fullmatch(r"volume/\w+\.py", name)),
                          *([handler_file] if handler_file else [])})
        sent = set().union(*(answer_key_literals(read(name)) for name in sources))
        problems = keys_read_problems(found, KEYS_READS, sent, sources)
        if problems:
            self.fail("\n".join(problems))

    def test_every_worker_path_the_player_names_is_served(self):
        routes_by_path = {route.split(" ", 1)[1] for route in [*self.routes, *ROUTES]}
        named = {}
        pages = [PAGE] + [name for name in self.tracked
                          if (name.startswith("ui/") and name.endswith(".js")) or
                          (name.startswith("app/") and name.endswith(".html")) or
                          (re.fullmatch(r"desktop/[\w-]+\.js", name) and "/test-" not in name)]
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
