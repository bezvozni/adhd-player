"""The exe carries no ffmpeg (docs/adr/0002): which one the player uses, when it installs one, when it asks."""
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ffmpeg_tool
from tests.paths import ROOT

NEW = {"text": "9.1-essentials_build-www.gyan.dev", "release": (9, 1, 0), "https": True}
OLD = {"text": "4.2.7-0ubuntu0.1", "release": (4, 2, 7), "https": True}


class Lookup(unittest.TestCase):
    """A scratch tools folder and a scratch "system"; no program is started and nothing is downloaded."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        home = Path(self.dir.name)
        self.tools, self.system = home / "tools", home / "system"
        self.versions = {}                      # path -> what read_version answers; a missing path does not run
        self.on_path = []
        patches = [
            mock.patch.object(ffmpeg_tool, "TOOLS", self.tools),
            mock.patch.object(ffmpeg_tool, "SETTINGS", home / "state" / "ffmpeg.json"),
            mock.patch.object(ffmpeg_tool, "SUFFIX", ".exe"),
            mock.patch.object(ffmpeg_tool, "_chosen", None),
            mock.patch.object(ffmpeg_tool, "_state", {"state": "unknown"}),
            mock.patch.object(ffmpeg_tool, "_said", None),
            mock.patch.object(ffmpeg_tool, "_tried", None),
            mock.patch.object(ffmpeg_tool, "log", lambda *a: None),
            mock.patch.object(ffmpeg_tool, "read_version", lambda path: self.versions.get(str(path))),
            mock.patch.object(ffmpeg_tool.desktop, "system_programs",
                              lambda name: [p for p in self.on_path if Path(p).stem == name]),
            mock.patch.object(ffmpeg_tool.sys, "platform", "win32"),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("MUSIC_NO_INSTALL", None)
        self.installs = mock.patch.object(ffmpeg_tool.desktop, "system_install", return_value=False).start()
        self.copies = mock.patch.object(ffmpeg_tool, "install_folder_copy").start()
        self.addCleanup(mock.patch.stopall)

    def program(self, folder, info, name="ffmpeg", probe=True):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + ".exe")
        path.write_bytes(b"")
        if probe:
            (folder / "ffprobe.exe").write_bytes(b"")
        self.versions[str(path)] = info
        return path

    def in_system(self, folder, info, probe=True):
        path = self.program(self.system / folder, info, probe=probe)
        self.on_path.append(str(path))
        if probe:
            self.on_path.append(str(path.with_name("ffprobe.exe")))
        return path

    def in_folder(self, info):
        return self.program(self.tools / "ffmpeg" / "bin", info)

    def test_the_copy_in_the_players_folder_is_used_first_and_never_questioned(self):
        own = self.in_folder(dict(OLD, text="4.0", release=(4, 0, 0)))   # what an older exe unpacked, whatever it is
        self.in_system("new", NEW)
        state = ffmpeg_tool.ensure()
        self.assertEqual((state["state"], state["source"]), ("ok", "folder"))
        self.assertEqual(ffmpeg_tool.ffmpeg(), own)
        self.assertEqual(ffmpeg_tool.ffprobe(), own.with_name("ffprobe.exe"))
        self.installs.assert_not_called()
        self.copies.assert_not_called()

    def test_a_fitting_system_ffmpeg_is_used_and_nothing_is_installed(self):
        system = self.in_system("a", NEW)
        state = ffmpeg_tool.ensure()
        self.assertEqual((state["state"], state["source"], state["version"]), ("ok", "system", "9.1"))
        self.assertEqual(ffmpeg_tool.ffmpeg(), system)
        self.assertEqual(ffmpeg_tool.location(), str(system.parent))
        self.installs.assert_not_called()
        self.copies.assert_not_called()

    def test_a_system_ffmpeg_that_is_too_old_is_kept_in_use_and_the_listener_is_asked(self):
        system = self.in_system("a", OLD)
        state = ffmpeg_tool.ensure()
        self.assertEqual((state["state"], state["reason"], state["version"]), ("question", "old", "4.2.7"))
        self.assertEqual(ffmpeg_tool.status()["needs"], "5.0")
        self.assertEqual(ffmpeg_tool.ffmpeg(), system, "the player keeps working while the question is open")
        self.installs.assert_not_called()       # their own installation is not changed without an answer
        self.copies.assert_not_called()

    def test_ffprobe_and_https_are_required_too(self):
        self.in_system("a", NEW, probe=False)
        self.assertEqual(ffmpeg_tool.ensure()["reason"], "no_ffprobe")
        self.on_path.clear()
        self.in_system("b", dict(NEW, https=False))
        self.assertEqual(ffmpeg_tool.ensure()["reason"], "no_https")

    def test_a_development_build_has_no_release_number_and_fits(self):
        self.in_system("a", {"text": "N-118193-g0ab1c2d3e4", "release": None, "https": True})
        state = ffmpeg_tool.ensure()
        self.assertEqual((state["state"], state["version"]), ("ok", "N-118193-g0ab1c2d3e4"))

    def test_leave_it_is_remembered_until_the_version_changes(self):
        system = self.in_system("a", OLD)
        ffmpeg_tool.ensure()
        state = ffmpeg_tool.choose("keep")
        self.assertEqual((state["state"], state["kept"]), ("ok", "old"))
        self.assertEqual(ffmpeg_tool.ensure()["state"], "ok", "not asked again after a restart")
        self.versions[str(system)] = dict(OLD, text="4.4.2", release=(4, 4, 2))
        self.assertEqual(ffmpeg_tool.ensure()["state"], "question", "another old version: asked again")
        self.installs.assert_not_called()

    def test_no_ffmpeg_at_all_installs_the_system_one_without_a_question(self):
        def install(package, log):
            self.in_system("winget", NEW)
            return True
        self.installs.side_effect = install
        state = ffmpeg_tool.ensure()
        self.installs.assert_called_once()
        self.assertEqual(self.installs.call_args[0][0], ffmpeg_tool.PACKAGE)
        self.assertEqual((state["state"], state["source"]), ("ok", "system"))
        self.copies.assert_not_called()

    def test_without_a_package_manager_the_copy_goes_into_the_players_folder(self):
        self.copies.side_effect = lambda progress: self.in_folder(NEW)
        state = ffmpeg_tool.ensure()
        self.installs.assert_called_once()
        self.copies.assert_called_once()
        self.assertEqual((state["state"], state["source"]), ("ok", "folder"))

    def test_a_failed_download_is_reported_and_leaves_the_player_as_it_was(self):
        self.copies.side_effect = OSError("no network")
        state = ffmpeg_tool.ensure()
        self.assertEqual((state["state"], state["error"]), ("missing", "download_failed"))
        self.assertFalse(ffmpeg_tool.ffmpeg().exists())

    def test_nothing_is_installed_off_windows_or_when_the_environment_forbids_it(self):
        with mock.patch.object(ffmpeg_tool.sys, "platform", "linux"):
            self.assertEqual(ffmpeg_tool.ensure()["state"], "missing")
        os.environ["MUSIC_NO_INSTALL"] = "1"
        self.assertEqual(ffmpeg_tool.ensure()["state"], "missing")
        self.installs.assert_not_called()
        self.copies.assert_not_called()

    def test_the_answer_update_installs_the_system_one_and_the_new_copy_wins_over_the_old_on_path(self):
        old = self.in_system("a", OLD)
        ffmpeg_tool.ensure()

        def install(package, log):
            self.in_system("winget", NEW)       # PATH still lists the old one first
            return True
        self.installs.side_effect = install
        state = ffmpeg_tool.choose("system")
        self.assertEqual((state["state"], state["version"]), ("ok", "9.1"))
        self.assertNotEqual(ffmpeg_tool.ffmpeg(), old)
        self.assertEqual(ffmpeg_tool.ffmpeg().parent.name, "winget")

    def test_the_answer_update_that_fails_keeps_the_question_and_says_so(self):
        self.in_system("a", OLD)
        ffmpeg_tool.ensure()
        state = ffmpeg_tool.choose("system")
        self.assertEqual((state["state"], state["error"]), ("question", "system_install_failed"))

    def test_the_answer_separate_copy_leaves_the_system_one_alone(self):
        self.in_system("a", OLD)
        ffmpeg_tool.ensure()
        self.copies.side_effect = lambda progress: self.in_folder(NEW)
        state = ffmpeg_tool.choose("folder")
        self.assertEqual((state["state"], state["source"], state["version"]), ("ok", "folder", "9.1"))
        self.installs.assert_not_called()

    def test_a_second_click_during_an_installation_does_not_queue_another_one(self):
        self.in_system("a", OLD)
        ffmpeg_tool.ensure()
        with mock.patch.object(ffmpeg_tool, "_work") as busy:
            busy.acquire.return_value = False
            ffmpeg_tool.choose("folder")
        self.copies.assert_not_called()

    def test_off_windows_an_answer_installs_nothing(self):
        with mock.patch.object(ffmpeg_tool.sys, "platform", "linux"):
            self.assertFalse(ffmpeg_tool.status()["installable"])
            state = ffmpeg_tool.choose("folder")
        self.assertEqual((state["state"], state["error"]), ("missing", "not_installable"))
        self.copies.assert_not_called()
        self.installs.assert_not_called()

    def test_the_worker_looks_again_later_so_a_launch_without_the_internet_gets_its_ffmpeg(self):
        self.copies.side_effect = OSError("offline")
        clock = [1000.0]
        passes = []

        def pause(seconds):
            passes.append((ffmpeg_tool.status()["state"], self.copies.call_count))
            clock[0] += seconds
            if len(passes) == 2:
                clock[0] += ffmpeg_tool.RETRY_S
                self.copies.side_effect = lambda progress: self.in_folder(NEW)   # the network is back
            if len(passes) == 3:
                raise KeyboardInterrupt
        with mock.patch.object(ffmpeg_tool.time, "sleep", side_effect=pause), \
                mock.patch.object(ffmpeg_tool.time, "monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(KeyboardInterrupt):
                ffmpeg_tool.maintain()
        # The second pass comes too soon after the failure: it looks, and does not download 100 MB again.
        self.assertEqual(passes, [("missing", 1), ("missing", 1), ("ok", 2)])

    def test_an_unknown_answer_is_refused(self):
        with self.assertRaises(ValueError):
            ffmpeg_tool.choose("delete")

    def test_before_any_check_callers_get_a_path_and_fail_as_with_any_missing_program(self):
        self.assertEqual(ffmpeg_tool.ffmpeg(), self.tools / "ffmpeg" / "bin" / "ffmpeg.exe")
        self.assertIsNone(ffmpeg_tool.location())


class Versions(unittest.TestCase):
    def read(self, first_line, protocols="Input:\n  file\n  https\n  pipe\nOutput:\n  file\n"):
        def run(argv, **kw):
            text = protocols if "-protocols" in argv else first_line + "\nbuilt with gcc\nconfiguration: --enable-gpl\n"
            return SimpleNamespace(returncode=0, stdout=text.encode())
        with mock.patch.object(ffmpeg_tool.subprocess, "run", side_effect=run):
            return ffmpeg_tool.read_version("ffmpeg")

    def test_release_numbers_of_the_usual_builds(self):
        for line, release, shown in (
                ("ffmpeg version 7.1.1-essentials_build-www.gyan.dev Copyright (c) 2000-2025", (7, 1, 1), "7.1.1"),
                ("ffmpeg version 9.1-full_build-www.gyan.dev Copyright (c) 2000-2026", (9, 1, 0), "9.1"),
                ("ffmpeg version n6.1 Copyright (c) 2000-2023", (6, 1, 0), "6.1"),
                ("ffmpeg version 4.2.7-0ubuntu0.1 Copyright (c) 2000-2022", (4, 2, 7), "4.2.7")):
            info = self.read(line)
            self.assertEqual(info["release"], release, line)
            self.assertEqual(ffmpeg_tool.short(info), shown)
            self.assertTrue(info["https"])

    def test_development_builds_have_no_release_number(self):
        for line in ("ffmpeg version N-118193-g0ab1c2d3e4-20261207 Copyright",
                     "ffmpeg version 2026-12-07-git-8f9c584491-essentials_build-www.gyan.dev Copyright"):
            self.assertIsNone(self.read(line)["release"], line)

    def test_a_build_without_https_is_seen(self):
        self.assertFalse(self.read("ffmpeg version 7.0 Copyright", protocols="Input:\n  file\n  pipe\n")["https"])

    def test_something_that_is_not_ffmpeg_does_not_count(self):
        self.assertIsNone(self.read("Usage: something else"))
        with mock.patch.object(ffmpeg_tool.subprocess, "run", side_effect=OSError("not a program")):
            self.assertIsNone(ffmpeg_tool.read_version("ffmpeg"))


class FolderCopy(unittest.TestCase):
    """The download is a local file here: the archive layout of the release build, and its SHA-256 beside it."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name)
        patch = mock.patch.object(ffmpeg_tool, "TOOLS", self.home / "tools")
        patch.start()
        self.addCleanup(patch.stop)

    def release(self, members, sha=None):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            for name, data in members.items():
                archive.writestr("ffmpeg-9.1-essentials_build/" + name, data)
        path = self.home / "ffmpeg-release-essentials.zip"
        path.write_bytes(packed.getvalue())
        Path(str(path) + ".sha256").write_text(sha or hashlib.sha256(packed.getvalue()).hexdigest(), encoding="ascii")
        return path.as_uri()

    def test_only_the_two_programs_and_the_licence_are_unpacked(self):
        url = self.release({"bin/ffmpeg.exe": b"ffmpeg", "bin/ffprobe.exe": b"ffprobe", "bin/ffplay.exe": b"ffplay",
                            "LICENSE": b"GPL", "doc/ffmpeg.html": b"docs", "presets/x.ffpreset": b"p"})
        seen = []
        ffmpeg_tool.install_folder_copy(seen.append, release=url)
        target = self.home / "tools" / "ffmpeg"
        self.assertEqual(sorted(p.name for p in (target / "bin").iterdir()), ["LICENSE", "ffmpeg.exe", "ffprobe.exe"])
        self.assertEqual((target / "bin" / "ffprobe.exe").read_bytes(), b"ffprobe")
        self.assertEqual(seen[-1], 100)
        self.assertFalse((target / "download.part").exists(), "the archive is not kept")

    def test_a_download_that_differs_from_the_published_sha256_is_not_unpacked(self):
        url = self.release({"bin/ffmpeg.exe": b"ffmpeg", "bin/ffprobe.exe": b"ffprobe"}, sha="0" * 64)
        with self.assertRaises(ValueError):
            ffmpeg_tool.install_folder_copy(release=url)
        target = self.home / "tools" / "ffmpeg"
        self.assertEqual(list((target / "bin").iterdir()), [])
        self.assertFalse((target / "download.part").exists())

    def test_an_archive_without_the_programs_is_refused(self):
        url = self.release({"bin/ffmpeg.exe": b"ffmpeg", "README.txt": b"x"})
        with self.assertRaises(ValueError):
            ffmpeg_tool.install_folder_copy(release=url)
        self.assertFalse((self.home / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe").exists())

    def test_the_download_comes_from_the_official_release_builds_over_https(self):
        self.assertTrue(ffmpeg_tool.RELEASE_ZIP.startswith("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-"))


class WindowsSystem(unittest.TestCase):
    """desktop/windows: where a system ffmpeg is looked for, and the winget call (mocked: no Windows here)."""

    def setUp(self):
        import desktop.windows as windows
        self.windows = windows
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name)

    def exe(self, *parts):
        path = self.home.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return str(path)

    def test_programs_installed_after_the_worker_started_are_found(self):
        on_path = self.exe("on-path", "ffmpeg.exe")
        fresh = self.exe("fresh", "ffmpeg.exe")           # in the registry's PATH, not yet in this process's
        link = self.exe("local", "Microsoft", "WinGet", "Links", "ffmpeg.exe")
        package = self.exe("local", "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg.Essentials_x", "ffmpeg-9.1", "bin",
                           "ffmpeg.exe")
        with mock.patch.object(self.windows.shutil, "which", return_value=on_path), \
                mock.patch.object(self.windows, "registry_path", return_value=[str(self.home / "fresh"),
                                                                              str(self.home / "gone")]), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.home / "local")}):
            found = self.windows.system_programs("ffmpeg")
        self.assertEqual(found, [os.path.abspath(p) for p in (on_path, fresh, link, package)])

    def test_nothing_found_is_an_empty_list(self):
        with mock.patch.object(self.windows.shutil, "which", return_value=None), \
                mock.patch.object(self.windows, "registry_path", side_effect=OSError("no registry")), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.home / "local")}):
            self.assertEqual(self.windows.system_programs("ffmpeg"), [])

    def test_winget_installs_silently_for_the_user_and_already_current_is_fine(self):
        for code, expected in ((0, True), (0x8A15002B, True), (0x8A15002B - (1 << 32), True), (1, False)):
            done = SimpleNamespace(returncode=code, stdout=b"...\nNo package found\n")
            with mock.patch.object(self.windows.shutil, "which", return_value="winget.exe"), \
                    mock.patch.object(self.windows.subprocess, "run", return_value=done) as run:
                self.assertIs(self.windows.system_install("Gyan.FFmpeg.Essentials", lambda *a: None), expected, code)
            argv = run.call_args[0][0]
            self.assertEqual(argv[:4], ["winget.exe", "install", "--id", "Gyan.FFmpeg.Essentials"])
            for flag in ("--exact", "--silent", "--accept-package-agreements", "--accept-source-agreements",
                         "--disable-interactivity"):
                self.assertIn(flag, argv)

    def test_a_pc_without_winget_installs_nothing(self):
        with mock.patch.object(self.windows.shutil, "which", return_value=None), \
                mock.patch.object(self.windows.subprocess, "run") as run:
            self.assertFalse(self.windows.system_install("Gyan.FFmpeg.Essentials", lambda *a: None))
        run.assert_not_called()

    def test_the_portable_backend_offers_what_is_on_path_and_installs_nothing(self):
        import desktop.portable as portable
        with mock.patch.object(portable.shutil, "which", return_value="/usr/bin/ffmpeg"):
            self.assertEqual(portable.system_programs("ffmpeg"), ["/usr/bin/ffmpeg"])
        self.assertFalse(portable.system_install("ffmpeg"))


class Callers(unittest.TestCase):
    def test_no_module_builds_the_path_of_a_bundled_ffmpeg_itself(self):
        offenders = []
        for path in sorted(ROOT.glob("*.py")) + sorted((ROOT / "sources").glob("*.py")):
            if path.name == "ffmpeg_tool.py":
                continue
            text = path.read_text(encoding="utf-8")
            if "ffmpeg.exe" in text or "ffprobe.exe" in text or '"ffmpeg", "-' in text or "'ffmpeg', '-" in text:
                offenders.append(path.name)
        self.assertEqual(offenders, [], "ask ffmpeg_tool.ffmpeg() / ffprobe()")

    def test_the_worker_checks_ffmpeg_when_it_starts(self):
        self.assertIn("ffmpeg_tool.maintain", (ROOT / "worker.py").read_text(encoding="utf-8"))


class Api(unittest.TestCase):
    def post(self, body, origin=None):
        import server
        sent = []
        handler = SimpleNamespace(headers={"Origin": origin} if origin else {},
                                  _send=lambda code, text: sent.append((code, text)) or code)
        with mock.patch.object(server.threading, "Thread") as thread:
            result = server.post_ffmpeg(handler, body)
        return result, sent, thread

    def test_an_answer_starts_the_work_in_the_background(self):
        result, sent, thread = self.post({"action": "folder"})
        self.assertIsNone(result)
        self.assertEqual(thread.call_args[1]["args"], ("folder",))
        thread.return_value.start.assert_called_once()

    def test_unknown_answers_and_other_web_pages_are_refused(self):
        result, sent, thread = self.post({"action": "format-c"})
        self.assertEqual(result, 400)
        result, sent, thread_2 = self.post({"action": "folder"}, origin="https://example.com")
        self.assertEqual(result, 403)
        thread.assert_not_called()
        thread_2.assert_not_called()

    def test_the_tray_and_the_page_get_the_state(self):
        import server
        state = {"state": "question", "source": "system", "version": "4.2.7", "reason": "old", "needs": "5.0"}
        with mock.patch.object(server.ffmpeg_tool, "status", return_value=state), \
                mock.patch.object(server.resource_usage, "snapshot", return_value=None):
            accounts = server.account_states()
        self.assertEqual((accounts["ffmpeg"], accounts["ffmpeg_version"], accounts["ffmpeg_source"]),
                         ("question", "4.2.7", "system"))
        self.assertEqual(json.loads(json.dumps(ffmpeg_tool.status()))["needs"], "5.0")


if __name__ == "__main__":
    unittest.main()
