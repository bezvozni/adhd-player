"""M58: the pieces of the Windows .exe build that can be checked on any OS (the build itself runs in CI on Windows)."""
import importlib.util
import inspect
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from tests.paths import ROOT

HERE = ROOT
spec = importlib.util.spec_from_file_location("exe_build", HERE / "desktop" / "windows" / "exe" / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class ExeBuild(unittest.TestCase):
    def test_payload_has_the_player_and_not_the_build_or_ci(self):
        names = build.tracked_files()
        for needed in ("music.py", "player.html", "desktop/windows/hotkeys/keys.py", "desktop/windows/volume.py"):
            self.assertIn(needed, names)
        self.assertFalse([n for n in names if n.startswith((".github/", "tests/", "desktop/windows/exe/"))])
        self.assertNotIn("desktop/main.js", names)

    def test_the_administrator_helper_and_the_keys_use_the_same_names(self):
        """ADR-0008: three programs that never share code have to agree on these."""
        folder = HERE / "desktop/windows"
        helper, switch, keys = ((folder / name).read_text(encoding="utf-8") for name in
                                ("exe/admin_keys_helper.c", "exe/AdminKeys.cs", "hotkeys/keys.py"))
        self.assertEqual(re.search(r'TaskName = "([^"]+)"', switch).group(1),
                         re.search(r'HELPER_TASK, HELPER_TITLE = "([^"]+)"', keys).group(1))
        self.assertIn('TITLE[] = L"ADHD Player keys helper"', helper)
        for name in ("ADHDPlayerKeyEvent", "ADHDPlayerVolumeKey", "ADHDPlayerSkipKey", "ADHDPlayerKeys"):
            self.assertIn(f'"{name}"', helper)
            self.assertIn(f'"{name}"', keys)
        for name in ("ADHD Player keys", "ADHDPlayerKeys.exe", "ADHD Player keys helper"):
            self.assertIn(f'"{name}"', keys)

    def test_the_administrator_helper_stays_small_and_closed(self):
        """ADR-0008: what runs as administrator takes no arguments, opens no files, has no network and no runtime
        library (tests/exe/test_keys_admin_live.py checks what the built one loads)."""
        helper = (HERE / "desktop/windows/exe/admin_keys_helper.c").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"#include (\S+)", helper), ["<windows.h>"])
        for word in ("CommandLine", "CreateFile", "CreateProcess", "ShellExecute", "LoadLibrary", "GetProcAddress",
                     "RegOpen", "Environment", "WinExec", "Socket"):
            self.assertNotIn(word, helper)
        body = re.search(r"types_nothing\(int vk\)\n\{(.*?)\n\}", helper, re.S).group(1)
        listed = [(int(a, 16), int(b, 16)) for a, b in re.findall(r"\(vk >= (0x\w+) && vk <= (0x\w+)\)", body)]
        self.assertEqual(body.count("vk"), 2 * len(listed), "a key is let through in a form this test does not read")
        for vk in [*range(0x30, 0x5B), 0x20, 0x0D, 0x08, 0x09, *range(0x60, 0x70), *range(0xBA, 0xE3)]:
            self.assertFalse(any(a <= vk <= b for a, b in listed), f"{vk:#x} types something")

    def test_icon_wraps_the_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = build.icon(Path(tmp, "x.ico")).read_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, kind, count), (0, 1, 1))
        size, offset = struct.unpack("<II", data[14:22])
        self.assertEqual(data[offset:offset + 8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(offset + size, len(data))

    def test_bundled_runtime_requirements_match_the_checkout_pins(self):
        def pins(path):
            return {line.split("==")[0].lower(): line.split("==")[1].split(";")[0].strip()
                    for line in path.read_text().splitlines() if "==" in line and not line.startswith("#")}
        checkout, bundled = pins(HERE / "requirements.txt"), pins(HERE / "desktop/windows/exe/runtime-requirements.txt")
        for name, version in bundled.items():
            if name in checkout:
                self.assertEqual(version, checkout[name], name)
        self.assertNotIn("sentence-transformers", bundled)   # torch would make the first launch a 1 GB download

    def test_the_exe_carries_no_ffmpeg_and_ci_holds_its_size(self):
        """ADR-0002: ffmpeg was 60 MB of a 111 MB exe; the worker finds or installs one (ffmpeg_tool.py)."""
        source = (HERE / "desktop/windows/exe/build.py").read_text(encoding="utf-8")
        self.assertNotIn("ffmpeg.exe", source)
        self.assertNotIn("codexffmpeg", source)
        self.assertFalse(hasattr(build, "ffmpeg"))
        workflow = (HERE / ".github/workflows/windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("is inside the exe again", workflow)
        budget = re.search(r"\.Length -gt (\d+)MB\) \{ throw 'the exe is over its", workflow)
        self.assertIsNotNone(budget, "CI must fail an exe that is over its size budget")
        self.assertLessEqual(int(budget.group(1)), 5)

    def test_the_exe_carries_no_python_and_the_shell_gets_it_on_the_first_start(self):
        """ADR-0005: Python and its packages were 27 MB of the exe; the shell downloads them once (Runtime.cs)."""
        source = (HERE / "desktop/windows/exe/build.py").read_text(encoding="utf-8")
        self.assertNotIn("runtime/python", source, "nothing of Python goes into the payload")
        self.assertFalse(hasattr(build, "python_runtime"))
        payload = build.payload.__code__.co_varnames[:build.payload.__code__.co_argcount]
        self.assertEqual(payload, ("dest", "loader"))
        # The files a first launch needs are in the payload, and the shell that uses them is compiled in.
        names = build.tracked_files()
        self.assertIn("desktop/windows/runtime-lock.json", names)
        self.assertIn("desktop/windows/runtime_packages.py", names)
        self.assertIn('"Runtime.cs"', source)
        shell = (HERE / "desktop/windows/exe/Shell.cs").read_text(encoding="utf-8")
        self.assertRegex(shell, r"PythonRuntime\.Ensure\(\)[^\n]*return false;[\s\S]{0,300}new ProcessStartInfo\(Python\(true\)",
                         "the worker starts only after its Python is there")
        workflow = (HERE / ".github/workflows/windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("Python is inside the exe again", workflow)
        self.assertIn("'--prepare'", workflow)
        self.assertNotIn("pip install", source)

    def test_the_self_update_accepts_an_exe_as_small_as_this_one(self):
        """A running exe refuses to replace itself with a download it finds too small. While Python was inside, that
        floor was 10 MB; the exe is now about 1.5 MB, so a floor left in SelfUpdate.cs would stop every update."""
        source = (HERE / "desktop/windows/exe/SelfUpdate.cs").read_text(encoding="utf-8")
        for floor in re.findall(r"\.Length\s*<\s*([0-9][0-9 *]*)", source):
            size = 1
            for factor in floor.split("*"):
                size *= int(factor)
            self.assertLessEqual(size, 512 * 1024, "SelfUpdate.cs would refuse the exe this build makes: "
                                 "it needs the check by the release asset's size and SHA-256 instead of a minimum size")

    def test_the_lock_names_the_python_the_build_script_pins(self):
        lock = json.loads((HERE / "desktop/windows/runtime-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["python"], dict(version=build.PYTHON, url=build.PYTHON_URL, sha256=build.PYTHON_SHA256,
                                              size=build.PYTHON_SIZE))
        self.assertEqual(build.LOCK, HERE / "desktop" / "windows" / "runtime-lock.json")

    def test_the_shell_takes_python_only_from_python_org_and_checks_it(self):
        runtime = (HERE / "desktop/windows/exe/Runtime.cs").read_text(encoding="utf-8")
        self.assertIn('StartsWith("https://www.python.org/"', runtime)
        check, unpack = runtime.index('python["sha256"]'), runtime.index("ZipFile.ExtractToDirectory")
        self.assertLess(check, unpack, "the hash is compared before anything is unpacked")
        self.assertLess(runtime.index("Packages(partial);"), runtime.index("Directory.Move(partial, Folder)"),
                        "the runtime is renamed into place only when it is complete")

    def test_the_exe_carries_no_rclone(self):
        """ADR-0003: rclone was 22 MB of the exe for a sign-in the player now does itself (drive_audio.py)."""
        source = (HERE / "desktop/windows/exe/build.py").read_text(encoding="utf-8")
        self.assertNotIn("rclone/rclone/releases", source)
        self.assertNotIn("rclone.exe", source)
        self.assertFalse(hasattr(build, "rclone"))
        workflow = (HERE / ".github/workflows/windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("ffmpeg or rclone is inside the exe again", workflow)
        self.assertNotIn("rclone.exe", workflow)

    def test_tools_folder_follows_music_tools(self):
        env = dict(os.environ, MUSIC_TOOLS=str(HERE / "some-tools"))
        out = subprocess.run([sys.executable, "-B", "-c", "import music; print(music.TOOLS)"], cwd=HERE, env=env,
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, str(HERE / "some-tools"))


class ExeRelease(unittest.TestCase):
    """Issue #107: the exe calls itself "exe-<12 hex digits of its commit>" (build.payload_id) and offers a release whose
    name differs from that and that came out after it was built. A release named otherwise (a tag exe-v*) would be
    offered again after it was installed, so the exe takes only commit-named releases, and a hand release never becomes
    the latest. Commit-named releases are tagged at the commit that was built and published only for a commit newer
    than the newest one, whose shell differs from it; builds from main publish one at a time."""

    def setUp(self):
        self.workflow = (HERE / ".github/workflows/windows-exe.yml").read_text(encoding="utf-8")
        source = (HERE / "desktop/windows/exe/SelfUpdate.cs").read_text(encoding="utf-8")
        self.check = source[source.index("public static void Check("):source.index("public static bool Apply(")]

    def jobs(self):
        """{job name: its text} of the workflow."""
        section = self.workflow[self.workflow.index("\njobs:\n"):]
        heads = list(re.finditer(r"^  ([\w-]+):[ \t]*$", section, re.M))
        return {head.group(1): section[head.start():heads[i + 1].start() if i + 1 < len(heads) else len(section)]
                for i, head in enumerate(heads)}

    def step(self, name):
        """The text of the step whose name starts with name, up to the next step."""
        start = self.workflow.index("\n      - name: " + name)
        end = self.workflow.find("\n      - ", start + 1)
        return self.workflow[start:end if end != -1 else len(self.workflow)]

    def test_the_exe_takes_only_a_release_named_by_a_commit(self):
        guard = re.search(r'if \(!System\.Text\.RegularExpressions\.Regex\.IsMatch\(tag, "([^"]+)"\)\)'
                          r' \{ Error = ([^;]+); return; \}', self.check)
        self.assertIsNotNone(guard, "SelfUpdate.Check must refuse a release whose tag is not exe-<12 hex digits>")
        taken = self.check.index("LatestTag = tag;")
        self.assertLess(guard.start(), taken, "the tag is checked before it is taken")
        self.assertIn("+ tag +", guard.group(2), "the menu names the release it does not take")
        self.assertLess(self.check.index('if (url == "") { Error = "в релизе нет exe"; return; }'), taken)
        self.assertNotIn('StartsWith("exe-"', self.check)
        pattern = guard.group(1)
        self.assertEqual(pattern, "^exe-[0-9a-f]{12}$")
        for tag in ("exe-4be8a17e5acf", "exe-0123456789ab"):
            self.assertRegex(tag, pattern)
        for tag in ("exe-v1.0", "exe-v1.2.3", "exe-v4be8a17e5ac", "exe-4be8a17e5ac", "exe-4be8a17e5acf0",
                    "exe-4BE8A17E5ACF", "exe-4be8a17e5acf-dirty-20261229120000", "v1.0", "4be8a17e5acf"):
            self.assertNotRegex(tag, pattern)
        # The exe's own name has the same 12 digits as the tag the workflow publishes.
        self.assertIn('"--short=12"', inspect.getsource(build.payload_id))
        self.assertIn("$tag = 'exe-' + (git rev-parse --short=12 HEAD)", self.step("Publish the exe for self-update"))

    def test_a_new_tag_is_made_at_the_commit_that_was_built(self):
        publish = self.step("Publish the exe for self-update")
        self.assertIn("$commit = git rev-parse HEAD", publish)
        creates = [line for line in self.workflow.splitlines() if "gh release create" in line]
        self.assertEqual(len(creates), 2, creates)
        for line in creates:
            if '"${{ github.ref_name }}"' in line:
                continue   # the release of a pushed tag: the tag is there already, and GitHub ignores --target for it
            self.assertIn(" --target $commit ", line, "without --target GitHub tags the head of main at that moment")
            self.assertIn(line, publish)

    def test_a_hand_release_never_becomes_the_latest(self):
        release = self.step("Release\n")
        self.assertIn("if: startsWith(github.ref, 'refs/tags/exe-v')", release)
        create = next(line for line in release.splitlines() if "gh release create" in line)
        self.assertIn('gh release create "${{ github.ref_name }}" ', create)
        self.assertTrue(create.rstrip().endswith(" --latest=false"),
                        "the exe looks only at the latest release: an exe-v* release there stops every self-update")

    def test_publishing_is_decided_against_the_newest_exe_release(self):
        run = self.step("Publish the exe for self-update")
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", run)
        code = "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))
        self.assertNotIn("HEAD~1", code, "a run that GitHub dropped while it waited would take its shell change along")
        # The newest commit-named release: drafts and exe-v* releases do not count.
        newest = run.index('gh api "repos/$env:GITHUB_REPOSITORY/releases?per_page=100" | ConvertFrom-Json')
        self.assertIn("Where-Object { -not $_.draft -and $_.tag_name -cmatch '^exe-[0-9a-f]{12}$' }", run)
        self.assertIn("Sort-Object published_at | Select-Object -Last 1", run)
        # Compared with the commit that release was built from: a commit at it or behind it publishes nothing.
        compare = run.index('gh api "repos/$env:GITHUB_REPOSITORY/compare/$($last.tag_name.Substring(4))...$commit"')
        skip = run.index("if ($cmp.status -in 'behind', 'identical') {")
        self.assertIn("; exit 0 }", run[skip:run.index("\n", skip)])
        # The shell counts as changed when it differs from that build, not from the commit before this one.
        fetch = run.index("git fetch -q --no-tags --depth=1 origin $base")
        diff = run.index("$changed = git diff --name-only $base HEAD -- desktop/windows/exe .github/workflows/windows-exe.yml")
        unchanged = run.index("if (-not $changed) {")
        create = run.index("gh release create $tag ")
        self.assertEqual([newest, compare, skip, fetch, diff, unchanged, create],
                         sorted([newest, compare, skip, fetch, diff, unchanged, create]))
        self.assertIn("$base = $cmp.base_commit.sha", run[skip:fetch])
        # A failed call stops the step instead of publishing or skipping on a guess; the next push tries again.
        self.assertEqual(run.count("if ($LASTEXITCODE -ne 0) { throw "), 3)

    def test_builds_from_main_publish_one_at_a_time(self):
        jobs = self.jobs()
        releasing = [name for name, text in jobs.items() if "gh release create" in text]
        self.assertTrue(releasing)
        for name in releasing:
            head = jobs[name][:jobs[name].index("\n    steps:\n") + 1]
            group = re.search(r"\n    concurrency:\n      group: ([^\n]+)\n      cancel-in-progress: false\n", head)
            self.assertIsNotNone(group, f"job {name} publishes releases without a concurrency group that waits")
            self.assertIn("github.event_name == 'push'", group.group(1))
            self.assertIn("github.ref == 'refs/heads/main'", group.group(1))


if __name__ == "__main__":
    unittest.main()
