"""The pull_request path filters of the two exe workflows cover what they build and run (#336).

`.github/workflows/windows-exe.yml` builds and smoke-tests the exe on a pull request only when the pull request
touches one of its `on.pull_request.paths`. The exe packs every file that `desktop/windows/exe/build.py`
`tracked_files()` returns, so a folder of that payload that no filter matches can change what the exe runs and still
merge without the exe build. Such a change publishes no new exe (only a change under desktop/windows/exe/ or to
windows-exe.yml does, AGENTS.md section 4): updates.py brings it to the installed players, and the exe build on main,
which runs on every push, is the first place its breakage shows. This test lists today's uncovered parts of the
payload in KNOWN_GAPS (they should be covered; a unit leaves the list when its filter lands) or NOT_NEEDED (packed,
but they do not change what the exe runs), and fails on any new one.

`.github/workflows/exe-live.yml` runs the live tests of the exe on a Windows runner (tests/exe/README.md). Its
pull_request paths must cover LIVE_REQUIRED, the files the live tests exercise directly; LIVE_KNOWN_GAPS lists
today's misses, and an entry leaves it when its filter lands.

This test edits no workflow and never asks for a windows-exe.yml edit on its own: any change to that file, a comment
included, publishes a new exe release, which every installed player with exe updates on takes (AGENTS.md section 4),
so the KNOWN_GAPS filters go in together with the next change to the exe (stage 7, shell and updates, of the
module plan in #14).

The workflows are read without PyYAML (it is not in requirements.txt): `pull_request_paths()` reads only the
`on: pull_request: paths:` list, in block or flow form, and fails with a message when it cannot. Patterns are matched
with GitHub's filter-pattern rules (the "Filter pattern cheat sheet" of the workflow syntax docs): `*` is any
characters but `/`, `**` any characters including `/`, `**/` any number of whole folders, including none. `?`, `+`,
`[...]` and a leading `!` (negation) are not implemented and fail the test with a message where they appear.
"""

import importlib.util
import re
import subprocess
import unittest
from pathlib import Path

from tests.paths import ROOT

THIS_FILE = "tests/repo/test_ci_paths.py"
EXE_WORKFLOW = ".github/workflows/windows-exe.yml"
LIVE_WORKFLOW = ".github/workflows/exe-live.yml"

# Units of the exe payload that no pull_request path of windows-exe.yml matches today, and that should be covered:
# code or data the exe runs or ships. A unit is a top-level folder with "/" or the name of a file in the root.
# A unit leaves this list when a filter for it lands in windows-exe.yml (with the next change to the exe): delete its
# line then. A new unit comes in only with its reason, when it cannot wait for that change; never edit windows-exe.yml
# just to cover it, because any change to that workflow publishes a new exe release (AGENTS.md section 4).
KNOWN_GAPS = {
    "volume/": "the volume module (docs/adr/0009, #280): shipped Python that the worker imports, since its volume "
               "owner thread (volume/owner.py, #285) is the one writer of the Windows volume",
    "selection/": "today the offline selection bench; the module plan (#14) moves the live selection code into this "
                  "package",
    "ui/": "the page's script blocks that player.html loads (ui/README.md); the exe's window shows them",
    "moments/": "the moments of a recording (#542): shipped Python that the snippet store (#543) will run on the PC",
    "track_media/": "the worker's per-track media (music video, live performance, lyrics, Genius notes, #274)",
    "jev_recording_v1.json": "the default task that jev_tasks.py (shipped, matched by *.py) reads",
    "updater/": "the update module (docs/adr/0011, #330): shipped Python; nothing imports it until the switch (step 19 "
                "of #330), and step 26 (the exe batch) adds updater/** to the filters",
}

# Units of the payload that no filter matches and that do not change what the exe runs: build.py packs them into the
# exe, but neither the shell nor the worker reads them. Each entry gives that reason; when unsure, a unit belongs in
# KNOWN_GAPS instead. Their only risk to the exe build is size: windows-exe.yml fails an exe over 5 MB, and a pull
# request that grows only these units does not run that build, so the build on main would fail first. That needs
# nothing more here: the exe is about 1.5 MB (tests/desktop/test_windows_exe.py) and these units together deflate to
# under 0.2 MB (2026-12-31), so it takes some 3.5 MB of compressed data, which means media, and AGENTS.md sections 7
# and 8 keep media out of git; a size check that fails on main stops the job before its publish step, so no player gets
# that exe; and a docs/** or dev/** filter would run the Windows build on every pull request that edits a note.
NOT_NEEDED = {
    ".gitignore": "read only by git; the exe's folder is not a git checkout and nothing the exe runs reads it",
    "AGENTS.md": "instructions for agents; nothing the exe runs reads it",
    "CLAUDE.md": "points agents at AGENTS.md; nothing the exe runs reads it",
    "CONTRIBUTING.md": "instructions for contributors; nothing the exe runs reads it",
    "README.md": "documentation; the worker only names it in its --help text",
    "requirements.txt": "the packages of a developer checkout and of CI; the exe installs its own from "
                        "desktop/windows/runtime-lock.json (docs/adr/0005), which desktop/** covers",
    "dev/": "the spec, notes and scripts a developer runs by hand (checks, model trials, the Vite live editor); the "
            "worker and the exe import nothing from it, and updates.py classify() puts it in no class that restarts",
    "docs/": "decision records and notes; nothing the exe runs reads them",
    "experiments/": "experiment write-ups, offline benches and lab scripts run by hand; nothing the worker or the exe "
                    "imports them, and updates.py classify() puts them in no class that restarts",
}

# What the live tests (tests/exe/, run by exe-live.yml) exercise directly, so a pull request that changes it must run
# them. An entry ending in "/" is a folder: every tracked file in it, and any new one, must be matched.
LIVE_REQUIRED = {
    "desktop/": "the tests build the exe from desktop/windows/exe/, unpack and start it, press the keys of "
                "desktop/windows/hotkeys/keys.py and set the volume through desktop/windows/volume.py",
    "music.py": "the exe starts the worker as `music.py ensure-worker` (Shell.cs); every test that starts the exe runs it",
    "worker.py": "the worker's main loop that music.py starts; the tests wait for it on 127.0.0.1:8791",
    "server.py": "answers what the tests ask the worker: /api/ping, /api/volume, /api/volume-wait, /api/alive, /api/cmd "
                 "and the page itself",
    "page_bus.py": "which page is active and the keys' commands to it; test_volume_e2e_live waits on /api/alive for it",
    "volume_events.py": "Windows' volume and its change events behind /api/volume and /api/volume-wait "
                        "(test_volume_live)",
    "updates.py": "the worker starts updates.watch(); e2e.py relies on the runner's worker never applying a new main; "
                  "test_update_restart_live runs its restart helper in the exe's folder (#406)",
    "ffmpeg_tool.py": "live.no_install() relies on it honouring MUSIC_NO_INSTALL, so the exe the tests start never "
                      "installs ffmpeg on the runner",
    "player.html": "the page that test_volume_e2e_live plays in Edge, with its volume flow",
    "volume/": "the volume module (docs/adr/0009): the worker's volume owner (volume/owner.py, #285) answers the "
               "keys and leads the page, and test_volume_e2e_live exercises it end to end",
    "tests/exe/": "the live tests themselves and their harness",
    LIVE_WORKFLOW: "the workflow that builds the exe and runs the live tests",
}

# Entries of LIVE_REQUIRED that exe-live.yml's pull_request paths do not cover today. When a filter for one lands in
# exe-live.yml (push paths too), delete its line. For a new entry prefer adding the filter: exe-live.yml publishes
# nothing, unlike windows-exe.yml. Closing the two below is #345 (updates.py got its filter with #406).
# "volume/**" and "player.html" are not listed: exe-live.yml on main has had both since #297.
LIVE_KNOWN_GAPS = {
    "music.py": "no *.py or music.py filter in exe-live.yml",
    "ffmpeg_tool.py": "no *.py or ffmpeg_tool.py filter in exe-live.yml",
}


class FilterError(ValueError):
    """A workflow's pull_request paths could not be read, or hold a pattern this test cannot match."""


# ---- reading `on: pull_request: paths:` without PyYAML ----

def _strip_comment(line):
    """The line without a trailing `# comment` (a `#` outside quotes, at the start or after whitespace)."""
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in "\"'" and (index == 0 or line[index - 1] in " \t[,"):
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index].rstrip()
    return line.rstrip()


def _content_lines(lines):
    """(index, indent, text) for every line that holds more than whitespace and a comment."""
    for index, raw in enumerate(lines):
        text = _strip_comment(raw)
        if text.strip():
            yield index, len(text) - len(text.lstrip(" ")), text.strip()


def _key(text, name):
    """The rest after `name:` when the line is that key (bare or quoted), else None."""
    match = re.match(r"""^(?:%s|"%s"|'%s')\s*:(?:\s+(.*))?$""" % ((re.escape(name),) * 3), text)
    return None if match is None else (match.group(1) or "").strip()


def _block(lines, start, parent_indent):
    """The content lines after line `start` that are indented deeper than `parent_indent`."""
    block = []
    for index, indent, text in _content_lines(lines[start + 1:]):
        if indent <= parent_indent:
            break
        block.append((start + 1 + index, indent, text))
    return block


def _scalar(text, where):
    """One YAML scalar of a paths list: double-quoted, single-quoted or plain."""
    text = text.strip()
    if not text:
        raise FilterError(f"{where}: an empty entry in the paths list")
    if text[0] == '"':
        if len(text) < 2 or text[-1] != '"':
            raise FilterError(f"{where}: unterminated double-quoted entry {text}")
        body, out, index = text[1:-1], [], 0
        while index < len(body):
            if body[index] == "\\":
                escaped = body[index + 1:index + 2]
                if escaped not in ('"', "\\", "/"):
                    raise FilterError(f"{where}: the escape \\{escaped} in {text} is not supported by {THIS_FILE}")
                out.append(escaped)
                index += 2
            elif body[index] == '"':
                raise FilterError(f"{where}: unescaped quote inside {text}")
            else:
                out.append(body[index])
                index += 1
        return "".join(out)
    if text[0] == "'":
        if len(text) < 2 or text[-1] != "'":
            raise FilterError(f"{where}: unterminated single-quoted entry {text}")
        return text[1:-1].replace("''", "'")
    if text[0] in "*&":
        raise FilterError(f"{where}: the unquoted entry {text} is a YAML alias or anchor, not a path; quote it")
    return text


def _flow_items(text, where):
    """The entries of a flow sequence `[a, "b", ...]` given as one string."""
    if not (text.startswith("[") and text.endswith("]")):
        raise FilterError(f"{where}: expected a list in [ ], found {text}")
    items, current, quote = [], [], None
    for char in text[1:-1]:
        if quote:
            current.append(char)
            if char == quote:
                quote = None
        elif char in "\"'" and not "".join(current).strip():
            quote = char
            current.append(char)
        elif char == ",":
            items.append("".join(current))
            current = []
        elif char in "[]{}":
            raise FilterError(f"{where}: a nested list or map in the paths list is not supported by {THIS_FILE}")
        else:
            current.append(char)
    if quote:
        raise FilterError(f"{where}: unterminated quote in the paths list")
    tail = "".join(current)
    if tail.strip() or items:   # "[a, b]" ends with "b"; "[a, b,]" ends with an empty tail
        items.append(tail)
    if items and not items[-1].strip():
        items.pop()
    return [_scalar(item, where) for item in items]


def pull_request_paths(text, name):
    """The entries of `on: pull_request: paths:` in a workflow's text, in order. FilterError names what is missing."""
    lines = text.splitlines()
    for index, indent, line in _content_lines(lines):
        if indent == 0 and _key(line, "on") is not None:
            on_index, inline = index, _key(line, "on")
            break
    else:
        raise FilterError(f"{name}: no top-level `on:` key found, so its pull_request paths cannot be read")
    if inline:
        raise FilterError(f"{name}: `on: {inline}` is written on one line; {THIS_FILE} reads only the block form "
                          "`on:` / `  pull_request:` / `    paths: [...]` (or a `- ` list)")
    on_block = _block(lines, on_index, 0)
    if not on_block:
        raise FilterError(f"{name}: the `on:` block is empty")
    child = on_block[0][1]
    found = [(i, indent, line) for i, indent, line in on_block if indent == child and _key(line, "pull_request") is not None]
    if not found:
        raise FilterError(f"{name}: no `pull_request:` under `on:`; this test expects the exe workflows to run on pull "
                          "requests with a paths list")
    pr_index, pr_indent, pr_line = found[0]
    if _key(pr_line, "pull_request"):
        raise FilterError(f"{name}: `{pr_line}` is written on one line; {THIS_FILE} reads only the block form")
    pr_block = _block(lines, pr_index, pr_indent)
    if not pr_block:
        raise FilterError(f"{name}: `pull_request:` has no `paths:` list, so every pull request would run it; "
                          f"{THIS_FILE} expects a paths list there")
    pr_child = pr_block[0][1]
    keys = [(i, indent, line) for i, indent, line in pr_block if indent == pr_child]
    if any(_key(line, "paths-ignore") is not None for _, _, line in keys):
        raise FilterError(f"{name}: `paths-ignore:` under pull_request is not supported by {THIS_FILE}")
    paths = [(i, indent, line) for i, indent, line in keys if _key(line, "paths") is not None]
    if not paths:
        raise FilterError(f"{name}: no `paths:` under `on: pull_request:`")
    paths_index, paths_indent, paths_line = paths[0]
    where = f"{name} line {paths_index + 1}"
    inline = _key(paths_line, "paths")
    rest = _block(lines, paths_index, paths_indent)
    if not rest and not inline:   # YAML also allows the `- ` entries at the key's own indent
        for i, indent, line in _content_lines(lines[paths_index + 1:]):
            if indent != paths_indent or not line.startswith("-"):
                break
            rest.append((paths_index + 1 + i, indent, line))
    if inline.startswith("["):
        joined = inline
        for _, _, line in rest:
            if joined.endswith("]"):
                break
            joined += " " + line
        if not joined.endswith("]"):
            raise FilterError(f"{where}: the paths list opened with [ is never closed")
        items = _flow_items(joined, where)
    elif inline:
        raise FilterError(f"{where}: `paths: {inline}` is neither a [ ] list nor followed by a `- ` list")
    else:
        items = []
        for i, _, line in rest:
            if not line.startswith("- ") and line != "-":
                raise FilterError(f"{name} line {i + 1}: expected a `- ` entry of the paths list, found {line}")
            items.append(_scalar(line[1:], f"{name} line {i + 1}"))
    if not items:
        raise FilterError(f"{where}: the paths list is empty")
    return items


# ---- GitHub's filter patterns ----

def compile_filter(pattern):
    """A regular expression that matches the paths GitHub's filter `pattern` matches (fullmatch)."""
    if pattern.startswith("!"):
        raise FilterError(f"the negative pattern {pattern!r} is not implemented in {THIS_FILE}: implement GitHub's "
                          "rule (patterns are read in order; a path is included when the last pattern that matches it "
                          "is not negated) with its cheat-sheet cases before using one")
    for char in "?+[]":
        if char in pattern:
            raise FilterError(f"the pattern {pattern!r} uses {char!r}, which {THIS_FILE} does not implement: add it to "
                              "compile_filter() with the cases of GitHub's filter pattern cheat sheet first")
    if not pattern:
        raise FilterError("an empty pattern")
    regex, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            regex.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            regex.append(".*")
            index += 2
        elif pattern[index] == "*":
            regex.append("[^/]*")
            index += 1
        else:
            regex.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(regex), re.DOTALL)


def matcher(patterns):
    """A function path -> bool: does any of the patterns match the path."""
    compiled = [compile_filter(pattern) for pattern in patterns]
    return lambda path: any(regex.fullmatch(path) for regex in compiled)


# ---- the checks, on plain data ----

def unit_of(path):
    """The top-level folder with "/" for a file in a folder, the file's name for a file in the root."""
    return path.split("/", 1)[0] + "/" if "/" in path else path


def uncovered_units(files, patterns):
    """{unit: [files of the unit no pattern matches]} for the files that no pattern matches."""
    covered, gaps = matcher(patterns), {}
    for path in sorted(files):
        if not covered(path):
            gaps.setdefault(unit_of(path), []).append(path)
    return gaps


def _examples(files):
    shown = ", ".join(files[:3])
    return shown + (f" and {len(files) - 3} more" if len(files) > 3 else "")


def payload_problems(gaps, known, not_needed):
    """What is wrong with KNOWN_GAPS and NOT_NEEDED against today's uncovered units, one message each."""
    problems = []
    for unit in sorted(set(known) & set(not_needed)):
        problems.append(f"{unit} is in both KNOWN_GAPS and NOT_NEEDED in {THIS_FILE}: keep it in one of them.")
    for unit in sorted(set(gaps) - set(known) - set(not_needed)):
        problems.append(
            f"{unit} is in the exe payload (desktop/windows/exe/build.py tracked_files()), but no pull_request path of "
            f"{EXE_WORKFLOW} matches {_examples(gaps[unit])}: a pull request that changes it merges without the exe "
            f"build. Add a filter for it to {EXE_WORKFLOW} together with the next change to the exe (any change to "
            "that workflow publishes a new exe release, which installed players with exe updates on take; stage 7 of "
            f"the module plan in #14), or list the unit in {THIS_FILE} with a reason: KNOWN_GAPS if it is code or data the exe runs, "
            "NOT_NEEDED if it is packed but neither the shell nor the worker reads it.")
    for unit in sorted(set(known) - set(gaps)):
        problems.append(f"{unit} is in KNOWN_GAPS in {THIS_FILE}, but {EXE_WORKFLOW} now covers it (or it is no longer "
                        "in the exe payload): delete it from KNOWN_GAPS.")
    for unit in sorted(set(not_needed) - set(gaps)):
        problems.append(f"{unit} is in NOT_NEEDED in {THIS_FILE}, but {EXE_WORKFLOW} now covers it (or it is no longer "
                        "in the exe payload): delete it from NOT_NEEDED.")
    return problems


def required_paths(entry, tracked):
    """The paths an entry of LIVE_REQUIRED must have matched: the file, or every tracked file of the folder and a new
    file at two depths (so that a list of today's files does not pass for the folder)."""
    if not entry.endswith("/"):
        return [entry] if entry in tracked else []
    inside = [path for path in tracked if path.startswith(entry)]
    return inside + [entry + "a-new-file.py", entry + "a-new-folder/a-new-file.py"] if inside else []


def live_problems(required, patterns, tracked, known):
    """What is wrong with exe-live.yml's coverage of LIVE_REQUIRED and with LIVE_KNOWN_GAPS, one message each."""
    covered, tracked, problems = matcher(patterns), set(tracked), []
    for entry in sorted(set(known) - set(required)):
        problems.append(f"{entry} is in LIVE_KNOWN_GAPS but not in LIVE_REQUIRED in {THIS_FILE}: delete it from "
                        "LIVE_KNOWN_GAPS (a gap is a required entry that the workflow misses).")
    for entry in sorted(required):
        wanted = required_paths(entry, tracked)
        if not wanted:
            problems.append(f"{entry} is in LIVE_REQUIRED in {THIS_FILE}, but no tracked file is there: it moved or "
                            "was deleted. Point LIVE_REQUIRED (and LIVE_KNOWN_GAPS) at its new place.")
            continue
        missed = [path for path in sorted(wanted) if not covered(path)]
        if missed and entry not in known:
            problems.append(
                f"{entry} is in LIVE_REQUIRED (the live tests exercise it), but the pull_request paths of "
                f"{LIVE_WORKFLOW} do not match {_examples(missed)}: a pull request that changes it merges without the "
                f"live tests. Add a filter for it to {LIVE_WORKFLOW} (its push paths too), or list it in "
                f"LIVE_KNOWN_GAPS in {THIS_FILE}.")
        if not missed and entry in known:
            problems.append(f"{entry} is in LIVE_KNOWN_GAPS in {THIS_FILE}, but {LIVE_WORKFLOW} now covers it: delete "
                            "it from LIVE_KNOWN_GAPS.")
    return problems


def list_problems(name, entries, units=True):
    """Malformed entries of one of the lists above: an empty or multi-line reason, a unit that is not a top-level name."""
    problems = []
    for entry, reason in entries.items():
        if not isinstance(reason, str) or not reason.strip() or "\n" in reason:
            problems.append(f"{entry} in {name} in {THIS_FILE} needs a one-line reason.")
        if units and entry.rstrip("/").count("/"):
            problems.append(f"{entry} in {name} in {THIS_FILE} is not a unit: use the top-level folder with a "
                            "trailing / or the name of a file in the root.")
    return problems


# ---- the repository ----

def tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in out.decode("utf-8").split("\0") if name]


def exe_payload():
    """What the exe packs: build.py's own tracked_files() (git ls-files minus SKIP_PREFIXES). Importing build.py only
    defines constants and functions; it builds nothing unless run as a script."""
    spec = importlib.util.spec_from_file_location("exe_build_for_ci_paths", ROOT / "desktop/windows/exe/build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    if Path(build.ROOT).resolve() != ROOT.resolve():
        raise AssertionError(f"desktop/windows/exe/build.py ROOT is {build.ROOT}, tests/paths.py ROOT is {ROOT}")
    return build.tracked_files()


def workflow_paths(name):
    return pull_request_paths((ROOT / name).read_text(encoding="utf-8"), name)


# ---- tests of the pure functions, on synthetic input ----

FLOW = """name: X
on:
  pull_request:
    paths: ["desktop/**", '*.py', app/**,   # a comment
            "tests/x_*.py"]
  push:
    branches: [main]
jobs: {}
"""

BLOCK = """name: Y
on:
  push:
    paths:
      - "not/these/**"
  pull_request:
    # a comment line
    paths:
      - "desktop/**"
      - 'server.py'   # trailing comment
      - volume/**

      - ".github/workflows/y.yml"
  schedule:
    - cron: "1 2 * * *"
jobs:
  a:
    paths:
      - "nor/these/**"
"""


class ReadPaths(unittest.TestCase):
    def test_flow_list_over_two_lines_with_quotes_and_a_comment(self):
        self.assertEqual(pull_request_paths(FLOW, "x.yml"), ["desktop/**", "*.py", "app/**", "tests/x_*.py"])

    def test_block_list_takes_only_pull_request(self):
        self.assertEqual(pull_request_paths(BLOCK, "y.yml"),
                         ["desktop/**", "server.py", "volume/**", ".github/workflows/y.yml"])

    def test_quoted_on_key_and_escapes(self):
        text = '"on":\n  pull_request:\n    paths: ["a\\"b", \'it\'\'s\', "c/\\\\d"]\n'
        self.assertEqual(pull_request_paths(text, "q.yml"), ['a"b', "it's", "c/\\d"])

    def test_block_entries_at_the_key_indent(self):
        text = "on:\n  pull_request:\n    paths:\n    - a/**\n    - 'b.py'\n    branches: [main]\n"
        self.assertEqual(pull_request_paths(text, "c.yml"), ["a/**", "b.py"])

    def test_trailing_comma_in_a_flow_list(self):
        text = "on:\n  pull_request:\n    paths: [a, b,]\n"
        self.assertEqual(pull_request_paths(text, "t.yml"), ["a", "b"])

    def test_missing_parts_fail_with_the_file_and_what_is_missing(self):
        cases = {
            "name: x\njobs: {}\n": "no top-level `on:`",
            "on: [push, pull_request]\n": "written on one line",
            "on:\n  push:\n    branches: [main]\n": "no `pull_request:`",
            "on:\n  pull_request:\n  push:\n": "has no `paths:` list",
            "on:\n  pull_request:\n    branches: [main]\n": "no `paths:` under",
            "on:\n  pull_request:\n    paths-ignore: [docs/**]\n": "paths-ignore",
            "on:\n  pull_request:\n    paths: [a, b\n  push:\n": "never closed",
            "on:\n  pull_request:\n    paths: []\n": "is empty",
            "on:\n  pull_request:\n    paths:\n      - a\n      b: c\n": "expected a `- ` entry",
            "on:\n  pull_request:\n    paths: [*.py]\n": "alias or anchor",
            "on:\n  pull_request:\n    paths: [a, [b]]\n": "nested",
        }
        for text, words in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(FilterError) as caught:
                    pull_request_paths(text, "w.yml")
                self.assertIn("w.yml", str(caught.exception))
                self.assertIn(words, str(caught.exception))

    def test_pull_request_target_is_not_pull_request(self):
        text = "on:\n  pull_request_target:\n    paths: [a]\n"
        with self.assertRaises(FilterError):
            pull_request_paths(text, "w.yml")


class Patterns(unittest.TestCase):
    # The cases of GitHub's filter pattern cheat sheet that use only *, ** and plain characters.
    MATCH = {
        "*": ["README.md", "server.rb"],
        "**": ["all/the/files.md", "README.md"],
        "*.js": ["app.js", "index.js"],
        "**.js": ["index.js", "js/index.js", "src/js/app.js"],
        "docs/*": ["docs/README.md", "docs/file.txt"],
        "docs/**": ["docs/README.md", "docs/mona/octocat.txt"],
        "docs/**/*.md": ["docs/README.md", "docs/mona/hello-world.md", "docs/a/markdown/file.md"],
        "**/docs/**": ["docs/hello.md", "dir/docs/my-file.txt", "space/docs/plan/space.doc"],
        "**/README.md": ["README.md", "js/README.md"],
        "**/*src/**": ["a/src/app.js", "my-src/code/js/app.js"],
        "**/*-post.md": ["my-post.md", "path/their-post.md"],
        "**/migrate-*.sql": ["migrate-10909.sql", "db/migrate-v1.0.sql", "db/sept/migrate-v1.sql"],
        # and two of this repository's own
        "tests/desktop/test_exe_*.py": ["tests/desktop/test_exe_unpack.py"],
        "rules/**": ["rules/titles.py", "rules/a/b/c.json"],
    }
    MISS = {
        "*": ["docs/README.md"],
        "*.js": ["js/index.js"],
        "*.py": ["sources/youtube.py", "volume/flow.py", "music.pyc"],
        "docs/*": ["docs/mona/octocat.txt", "docsx/a.md"],
        "docs/**": ["docsx/a.md", "my/docs/a.md"],
        "docs/**/*.md": ["docs/a.txt", "x/docs/a.md"],
        "desktop/**": ["desktopx/a.py", "a/desktop/b.py"],
        "player.html": ["ui/player.html", "player.htm", "player_html"],
        "tests/desktop/test_exe_*.py": ["tests/desktop/sub/test_exe_x.py", "tests/desktop/test_keys.py"],
    }

    def test_cheat_sheet_cases_match(self):
        for pattern, paths in self.MATCH.items():
            for path in paths:
                with self.subTest(pattern=pattern, path=path):
                    self.assertTrue(matcher([pattern])(path))

    def test_near_misses_do_not_match(self):
        for pattern, paths in self.MISS.items():
            for path in paths:
                with self.subTest(pattern=pattern, path=path):
                    self.assertFalse(matcher([pattern])(path))

    def test_unimplemented_syntax_fails_by_name(self):
        for pattern, words in {"!docs/**": "negative", "*.jsx?": "'?'", "a+": "'+'", "[CB]at": "'['"}.items():
            with self.subTest(pattern=pattern):
                with self.assertRaises(FilterError) as caught:
                    compile_filter(pattern)
                self.assertIn(words, str(caught.exception))
                self.assertIn(THIS_FILE, str(caught.exception))


class PayloadGaps(unittest.TestCase):
    FILES = ["music.py", "README.md", "sources/a.py", "volume/flow.py", "volume/__init__.py", "docs/adr/1.md",
             "ui/a.js", "desktop/x/y.cs"]
    PATTERNS = ["*.py", "sources/**", "desktop/**"]

    def test_uncovered_files_group_by_top_folder_or_root_name(self):
        self.assertEqual(uncovered_units(self.FILES, self.PATTERNS), {
            "README.md": ["README.md"], "docs/": ["docs/adr/1.md"], "ui/": ["ui/a.js"],
            "volume/": ["volume/__init__.py", "volume/flow.py"]})

    def test_listed_gaps_pass(self):
        gaps = uncovered_units(self.FILES, self.PATTERNS)
        self.assertEqual(payload_problems(gaps, {"volume/": "", "ui/": ""}, {"README.md": "", "docs/": ""}), [])

    def test_a_new_uncovered_folder_fails_and_says_what_to_do(self):
        gaps = uncovered_units(self.FILES + ["newmod/x.py"], self.PATTERNS)
        problems = payload_problems(gaps, {"volume/": "", "ui/": ""}, {"README.md": "", "docs/": ""})
        self.assertEqual(len(problems), 1)
        self.assertIn("newmod/ is in the exe payload", problems[0])
        self.assertIn("newmod/x.py", problems[0])
        self.assertIn(f"Add a filter for it to {EXE_WORKFLOW} together with the next change to the exe", problems[0])
        self.assertIn("KNOWN_GAPS", problems[0])
        self.assertIn("NOT_NEEDED", problems[0])

    def test_a_known_gap_that_got_a_filter_must_be_deleted(self):
        gaps = uncovered_units(self.FILES, self.PATTERNS + ["volume/**"])
        problems = payload_problems(gaps, {"volume/": "", "ui/": ""}, {"README.md": "", "docs/": ""})
        self.assertEqual(problems, [f"volume/ is in KNOWN_GAPS in {THIS_FILE}, but {EXE_WORKFLOW} now covers it (or it "
                                    "is no longer in the exe payload): delete it from KNOWN_GAPS."])

    def test_a_known_gap_half_covered_is_still_a_gap(self):
        gaps = uncovered_units(self.FILES, self.PATTERNS + ["volume/flow.py"])
        self.assertEqual(gaps["volume/"], ["volume/__init__.py"])
        self.assertEqual(payload_problems(gaps, {"volume/": "", "ui/": ""}, {"README.md": "", "docs/": ""}), [])

    def test_a_not_needed_unit_that_is_gone_must_be_deleted(self):
        gaps = uncovered_units([f for f in self.FILES if f != "README.md"], self.PATTERNS)
        problems = payload_problems(gaps, {"volume/": "", "ui/": ""}, {"README.md": "", "docs/": ""})
        self.assertEqual(len(problems), 1)
        self.assertIn("README.md is in NOT_NEEDED", problems[0])
        self.assertIn("delete it from NOT_NEEDED", problems[0])

    def test_a_unit_in_both_lists_fails(self):
        gaps = uncovered_units(self.FILES, self.PATTERNS)
        problems = payload_problems(gaps, {"volume/": "", "ui/": "", "docs/": ""}, {"README.md": "", "docs/": ""})
        self.assertEqual(problems, [f"docs/ is in both KNOWN_GAPS and NOT_NEEDED in {THIS_FILE}: keep it in one of them."])

    def test_list_entries_need_a_reason_and_a_unit(self):
        self.assertEqual(list_problems("L", {"a/": "why", "b.json": "why"}), [])
        problems = list_problems("L", {"a/": "", "b/c/": "why", "d": "two\nlines"})
        self.assertEqual(len(problems), 3)
        self.assertTrue(all(f"in L in {THIS_FILE}" in problem for problem in problems))


class LiveCoverage(unittest.TestCase):
    TRACKED = ["music.py", "server.py", "desktop/a.py", "desktop/w/b.cs", "tests/exe/run.py", "volume/flow.py"]
    REQUIRED = {"music.py": "", "server.py": "", "desktop/": "", "tests/exe/": ""}

    def test_covered_entries_pass(self):
        self.assertEqual(live_problems(self.REQUIRED, ["*.py", "desktop/**", "tests/exe/**"], self.TRACKED, {}), [])

    def test_an_uncovered_entry_fails_unless_listed(self):
        patterns = ["server.py", "desktop/**", "tests/exe/**"]
        problems = live_problems(self.REQUIRED, patterns, self.TRACKED, {})
        self.assertEqual(len(problems), 1)
        self.assertIn("music.py is in LIVE_REQUIRED", problems[0])
        self.assertIn(f"Add a filter for it to {LIVE_WORKFLOW}", problems[0])
        self.assertEqual(live_problems(self.REQUIRED, patterns, self.TRACKED, {"music.py": ""}), [])

    def test_a_folder_needs_new_files_covered_too(self):
        patterns = ["*.py", "desktop/a.py", "desktop/w/b.cs", "tests/exe/**"]
        problems = live_problems(self.REQUIRED, patterns, self.TRACKED, {})
        self.assertEqual(len(problems), 1)
        self.assertIn("desktop/ is in LIVE_REQUIRED", problems[0])
        self.assertIn("desktop/a-new-file.py", problems[0])

    def test_a_live_known_gap_that_got_a_filter_must_be_deleted(self):
        problems = live_problems(self.REQUIRED, ["*.py", "desktop/**", "tests/exe/**"], self.TRACKED, {"music.py": ""})
        self.assertEqual(problems, [f"music.py is in LIVE_KNOWN_GAPS in {THIS_FILE}, but {LIVE_WORKFLOW} now covers it: "
                                    "delete it from LIVE_KNOWN_GAPS."])

    def test_a_live_known_gap_must_be_required(self):
        problems = live_problems(self.REQUIRED, ["**"], self.TRACKED, {"player.py": ""})
        self.assertEqual(len(problems), 1)
        self.assertIn("player.py is in LIVE_KNOWN_GAPS but not in LIVE_REQUIRED", problems[0])

    def test_a_required_entry_that_moved_fails(self):
        problems = live_problems({**self.REQUIRED, "gone.py": "", "gone/": ""}, ["**"], self.TRACKED, {})
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("no tracked file is there" in problem for problem in problems))


# ---- the real repository ----

class RealWorkflows(unittest.TestCase):
    def test_the_lists_are_well_formed(self):
        problems = (list_problems("KNOWN_GAPS", KNOWN_GAPS) + list_problems("NOT_NEEDED", NOT_NEEDED)
                    + list_problems("LIVE_REQUIRED", LIVE_REQUIRED, units=False)
                    + list_problems("LIVE_KNOWN_GAPS", LIVE_KNOWN_GAPS, units=False))
        if problems:
            self.fail("\n" + "\n".join(problems))

    def test_windows_exe_paths_cover_the_exe_payload(self):
        try:
            gaps = uncovered_units(exe_payload(), workflow_paths(EXE_WORKFLOW))
        except FilterError as error:
            self.fail(f"{error}\n(raised while {THIS_FILE} read the pull_request paths of {EXE_WORKFLOW})")
        problems = payload_problems(gaps, KNOWN_GAPS, NOT_NEEDED)
        if problems:
            self.fail("\n\n" + "\n\n".join(problems))

    def test_exe_live_paths_cover_what_the_live_tests_run(self):
        try:
            problems = live_problems(LIVE_REQUIRED, workflow_paths(LIVE_WORKFLOW), tracked(), LIVE_KNOWN_GAPS)
        except FilterError as error:
            self.fail(f"{error}\n(raised while {THIS_FILE} read the pull_request paths of {LIVE_WORKFLOW})")
        if problems:
            self.fail("\n\n" + "\n\n".join(problems))


if __name__ == "__main__":
    unittest.main()
