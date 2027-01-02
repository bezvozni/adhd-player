"""The desktop adapter is the only OS-specific layer and every backend offers the same interface."""
import ast
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest

import desktop
from tests.paths import ROOT

INTERFACE = set(desktop.__all__) - {"PLAYER_URL", "open_signin"}  # shared, built on the backend
# Windows-only APIs and tools that must stay behind desktop/
OS_SPECIFIC = {"msvcrt", "winreg", "win32api", "win32con", "pywintypes", "comtypes", "pycaw"}


PRIVATE = {"auth", "browser", "cache", "library", "state", "models", "devtools", ".git", "__pycache__"}


def _source_files():
    """Python sources of the checkout. Private runtime folders are never entered: they can hold dead links."""
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in PRIVATE and not (Path(folder) == ROOT and d.startswith("."))]
        yield from (Path(folder, f) for f in files if f.endswith(".py"))


class DesktopAdapterTests(unittest.TestCase):
    def test_every_backend_offers_the_whole_interface(self):
        for name in ("desktop.windows", "desktop.portable"):
            backend = importlib.import_module(name)
            self.assertEqual({n for n in INTERFACE if not hasattr(backend, n)}, set(), name)

    def test_os_specific_code_lives_only_in_the_adapter(self):
        offenders = []
        for path in _source_files():
            rel = path.relative_to(ROOT)
            if rel.parts[0] == "desktop" or rel.name.startswith("test_") or rel.parts[:2] in (("tests", "exe"),
                                                                                                 ("tests", "soak")):
                continue                    # tests/exe drives Windows itself, on purpose (ADR-0007); tests/soak
                                            # reads the Windows peak meter of the live player's sound (#565)
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                if any(n.split(".")[0] in OS_SPECIFIC for n in names):
                    offenders.append(f"{rel}:{node.lineno}")
                if isinstance(node, ast.Attribute) and node.attr in ("startfile", "windll"):
                    offenders.append(f"{rel}:{node.lineno}")
        self.assertEqual(offenders, [])

    def test_single_instance_lock_is_exclusive_until_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = str(Path(tmp, "worker.lock"))
            self.assertFalse(desktop.is_locked(lock))
            held = desktop.single_instance(lock)
            self.assertIsNotNone(held)
            self.assertTrue(desktop.is_locked(lock))
            self.assertIsNone(desktop.single_instance(lock))
            held.close()
            self.assertFalse(desktop.is_locked(lock))

    def test_hotkey_script_and_autostart_ship_with_the_windows_backend(self):
        from desktop import windows
        self.assertEqual(windows.ROOT, ROOT)
        self.assertTrue(windows.KEYS_SCRIPT.is_file())
        self.assertFalse((ROOT / "desktop" / "windows" / "hotkeys" / "two-keys.ahk").exists())
        self.assertTrue((ROOT / "desktop" / "windows" / "install-startup.ps1").is_file())

    def test_keys_start_once_and_replace_the_old_autohotkey_script(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from desktop import windows
        ahk = fake_process({"name": "AutoHotkey64.exe", "cmdline": ["ahk.exe", "D:/x/hotkeys/two-keys.ahk"]})
        keys = fake_process({"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)]})
        import psutil
        no_stamp = patch.object(windows, "KEYS_STAMP", Path(tempfile.gettempdir()) / "no-such-dir-339" / "keys-code.json")
        with no_stamp, patch.object(psutil, "process_iter", return_value=[ahk]), \
                patch.object(windows.subprocess, "Popen") as run:
            self.assertTrue(windows.ensure_hotkeys(lambda *_: None))
        ahk.terminate.assert_called_once()
        self.assertEqual(run.call_args.args[0][-1], str(windows.KEYS_SCRIPT))
        with no_stamp, patch.object(psutil, "process_iter", return_value=[keys]), \
                patch.object(windows.subprocess, "Popen") as run:
            self.assertFalse(windows.ensure_hotkeys(lambda *_: None))
        run.assert_not_called()
        keys.terminate.assert_not_called()

    def test_keys_started_before_an_update_are_restarted(self):
        # Keys that wrote no stamp of their code (every copy before #339) are judged by the file times, as before.
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from desktop import windows
        code_at = windows.keys_code_time()
        old = fake_process({"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)],
                            "create_time": code_at - 600})
        fresh = fake_process(dict(old.info, create_time=code_at + 5))
        import psutil
        with patch.object(windows, "KEYS_STAMP", Path(tempfile.gettempdir()) / "no-such-dir-339" / "keys-code.json"), \
                patch.object(psutil, "process_iter", return_value=[old]), patch.object(windows.subprocess, "Popen") as run:
            self.assertTrue(windows.ensure_hotkeys(lambda *_: None))
        old.terminate.assert_called_once()
        run.assert_called_once()
        with patch.object(windows, "KEYS_STAMP", Path(tempfile.gettempdir()) / "no-such-dir-339" / "keys-code.json"), \
                patch.object(psutil, "process_iter", return_value=[fresh]), patch.object(windows.subprocess, "Popen") as run:
            self.assertFalse(windows.ensure_hotkeys(lambda *_: None))
        fresh.terminate.assert_not_called()
        run.assert_not_called()

    @unittest.skipIf(sys.platform == "win32", "portable backend")
    def test_portable_backend_has_no_global_hotkeys(self):
        self.assertFalse(desktop.ensure_hotkeys(lambda *_: None))


def fake_process(info, pid=None, unreadable=None):
    """A process as psutil gives it: as_dict(attrs) returns its details, or raises `unreadable`."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    def as_dict(attrs=None, ad_value=None):
        if unreadable is not None:
            raise unreadable
        return dict(info)
    return SimpleNamespace(pid=pid, info=dict(info), as_dict=as_dict, terminate=Mock(), wait=Mock())


class KeysScanSkipsUnreadableProcesses(unittest.TestCase):
    """#359: one process whose details cannot be read (WinError 87 from ReadProcessMemory on the listener's PC) used
    to end the whole scan, so the keys were never started again."""

    def ensure(self, *processes, log=lambda *_: None):
        import psutil
        from unittest.mock import patch
        from desktop import windows
        with patch.object(windows, "KEYS_STAMP", Path(tempfile.gettempdir()) / "no-such-dir-359" / "keys-code.json"), \
                patch.object(psutil, "process_iter", return_value=list(processes)), \
                patch.object(windows.subprocess, "Popen") as run:
            return windows.ensure_hotkeys(log), run

    def test_an_unreadable_process_is_skipped_and_the_keys_still_start(self):
        import psutil
        from desktop import windows
        broken = fake_process({}, unreadable=OSError(22, "The parameter is incorrect", None, 87))
        gone = fake_process({}, unreadable=psutil.NoSuchProcess(4))
        notes = []
        started, run = self.ensure(broken, gone, log=notes.append)
        self.assertTrue(started)
        self.assertEqual(run.call_args.args[0][-1], str(windows.KEYS_SCRIPT))
        self.assertEqual(notes, ["worker: player keys were not running — started"])

    def test_an_unreadable_process_does_not_hide_the_running_keys(self):
        from desktop import windows
        broken = fake_process({}, unreadable=OSError(22, "The parameter is incorrect", None, 87))
        keys = fake_process({"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)],
                             "create_time": windows.keys_code_time() + 5})
        started, run = self.ensure(broken, keys)
        self.assertFalse(started)
        run.assert_not_called()
        keys.terminate.assert_not_called()

    def test_a_keys_process_that_exits_while_it_is_replaced_does_not_stop_the_scan(self):
        import psutil
        from desktop import windows
        old = fake_process({"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)],
                            "create_time": windows.keys_code_time() - 600})
        old.terminate.side_effect = psutil.NoSuchProcess(7)
        started, run = self.ensure(old)
        self.assertTrue(started)
        run.assert_called_once()

    def test_the_scan_reads_each_process_on_its_own(self):
        # process_iter(attrs) reads inside the iterator, where one error ends it; the scan asks each process itself.
        import inspect
        from desktop import windows
        source = inspect.getsource(windows.ensure_hotkeys)
        self.assertIn("psutil.process_iter()", source)
        self.assertIn("as_dict(", source)


class KeysRestartOnlyForNewCode(unittest.TestCase):
    """#339: an update writes every file anew (updates.write_tree), so every file time moves. The worker restarts the
    keys only when keys.py or desktop/windows/volume.py now hold other code than the running keys started with, which
    the keys write into cache/keys-code.json as they start."""

    def setUp(self):
        from desktop import windows
        self.windows = windows
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        self.keys_py, self.volume_py = self.dir / "keys.py", self.dir / "volume.py"
        self.keys_py.write_text("keys v1", encoding="utf-8")
        self.volume_py.write_text("volume v1", encoding="utf-8")
        self.stamp = self.dir / "cache" / "keys-code.json"
        self.code = (self.keys_py, self.volume_py)
        self.started = os.path.getmtime(self.keys_py) - 600

    def process(self, pid, started=None):
        from types import SimpleNamespace
        from unittest.mock import Mock
        line = ["pythonw.exe", "-X", "utf8", "-B", str(self.windows.KEYS_SCRIPT)]
        return fake_process({"name": "pythonw.exe", "cmdline": line,
                             "create_time": self.started if started is None else started}, pid=pid)

    def ensure(self, *processes):
        """ensure_hotkeys over these processes, with the code files and the stamp in the test's folder. Returns
        (its result, the Popen mock)."""
        import psutil
        from unittest.mock import patch
        with patch.object(self.windows, "KEYS_CODE", self.code), patch.object(self.windows, "KEYS_STAMP", self.stamp), \
                patch.object(psutil, "process_iter", return_value=list(processes)), \
                patch.object(self.windows.subprocess, "Popen") as run:
            return self.windows.ensure_hotkeys(lambda *_: None), run

    def keys_start(self, pid=4242, parent=1000):
        """What keys.py run() does once it holds its mutex: stamp the code it loaded."""
        from desktop.windows.hotkeys import keys as K
        from unittest.mock import patch
        with patch.object(K.os, "getpid", return_value=pid), patch.object(K.os, "getppid", return_value=parent):
            K.stamp_code(K.code_id(self.code), self.stamp)

    def rewrite(self, path, text):
        """Write a file as an update does, with a file time well after the keys started."""
        path.write_text(text, encoding="utf-8")
        later = self.started + 900
        os.utime(path, (later, later))

    def test_an_update_that_leaves_the_keys_code_as_it_was_leaves_the_keys_running(self):
        self.keys_start(pid=4242)
        keys = self.process(4242)
        self.rewrite(self.keys_py, "keys v1")
        self.rewrite(self.volume_py, "volume v1")
        code_at = max(os.path.getmtime(p) for p in self.code)
        self.assertTrue(self.windows.stale_keys(keys.info["create_time"], code_at),
                        "the file times alone would restart these keys")
        started, run = self.ensure(keys)
        self.assertFalse(started)
        keys.terminate.assert_not_called()
        run.assert_not_called()

    def test_a_real_change_to_either_file_still_restarts_the_keys(self):
        for changed in ("keys", "volume"):
            with self.subTest(changed=changed):
                self.keys_py.write_text("keys v1", encoding="utf-8")
                self.volume_py.write_text("volume v1", encoding="utf-8")
                self.keys_start(pid=4242)
                keys = self.process(4242)
                self.rewrite(self.keys_py if changed == "keys" else self.volume_py, f"{changed} v2")
                started, run = self.ensure(keys)
                self.assertTrue(started)
                keys.terminate.assert_called_once()
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][-1], str(self.windows.KEYS_SCRIPT))

    def test_the_venv_launcher_of_the_keys_goes_by_its_child_s_stamp(self):
        # Under a venv, pythonw.exe starts the real interpreter as its child with the same command line: both match.
        self.keys_start(pid=4242, parent=4100)
        launcher, keys = self.process(4100), self.process(4242)
        self.rewrite(self.keys_py, "keys v1")
        started, run = self.ensure(launcher, keys)
        self.assertFalse(started)
        launcher.terminate.assert_not_called()
        keys.terminate.assert_not_called()
        run.assert_not_called()

    def test_keys_without_their_own_stamp_go_by_the_file_times(self):
        cases = {"no stamp": None, "another process's stamp": "other", "a broken stamp": "broken"}
        for name, kind in cases.items():
            with self.subTest(name):
                if self.stamp.exists():
                    self.stamp.unlink()
                if kind == "other":
                    self.keys_start(pid=777, parent=778)
                elif kind == "broken":
                    self.stamp.parent.mkdir(parents=True, exist_ok=True)
                    self.stamp.write_text("{not json", encoding="utf-8")
                old = self.process(4242)
                self.rewrite(self.keys_py, "keys v1")
                started, run = self.ensure(old)
                self.assertTrue(started)
                old.terminate.assert_called_once()
                fresh = self.process(4242, started=self.started + 905)
                started, run = self.ensure(fresh)
                self.assertFalse(started)
                fresh.terminate.assert_not_called()

    def test_the_keys_and_the_worker_read_the_code_the_same_way(self):
        from desktop.windows.hotkeys import keys as K
        self.assertEqual([Path(p).resolve() for p in K.CODE_FILES],
                         [Path(p).resolve() for p in self.windows.KEYS_CODE])
        self.assertEqual(K.code_id(), self.windows.keys_code_id())
        self.assertEqual(K.code_id(self.code), self.windows.keys_code_id(self.code))
        self.assertEqual(Path(K.CODE_STAMP).resolve(), Path(self.windows.KEYS_STAMP).resolve())
        self.assertNotEqual(self.windows.keys_code_id((self.keys_py, self.volume_py)),
                            self.windows.keys_code_id((self.volume_py, self.keys_py)))

    def test_the_stamp_names_the_keys_process_and_its_code(self):
        self.keys_start(pid=4242, parent=1000)
        self.assertEqual(self.windows.keys_stamp(self.stamp),
                         {"pid": 4242, "parent": 1000, "code": self.windows.keys_code_id(self.code)})
        self.assertEqual(list(self.stamp.parent.iterdir()), [self.stamp], "no partial file is left behind")

    def test_a_stamp_without_a_code_is_no_stamp(self):
        self.stamp.parent.mkdir(parents=True, exist_ok=True)
        for text in ('{"pid": 4242, "parent": 1000}', '{"pid": 4242, "code": ""}', '{"pid": 4242, "code": 7}',
                     '["not", "a", "stamp"]', '"code"', ''):
            with self.subTest(text):
                self.stamp.write_text(text, encoding="utf-8")
                self.assertEqual(self.windows.keys_stamp(self.stamp), {})
                keys = self.process(4242)
                self.rewrite(self.keys_py, "keys v1")
                started, run = self.ensure(keys)
                self.assertTrue(started, "judged by the file times, as keys from before #339")
                keys.terminate.assert_called_once()

    def test_a_stamp_that_could_not_be_written_leaves_the_last_one_whole(self):
        from desktop.windows.hotkeys import keys as K
        from unittest.mock import patch
        self.keys_start(pid=4242, parent=1000)
        before = self.stamp.read_bytes()
        with patch.object(K.os, "replace", side_effect=PermissionError("the worker is reading it")):
            K.stamp_code("another code", self.stamp)
        self.assertEqual(self.stamp.read_bytes(), before)

    def test_a_process_without_a_pid_never_matches_a_stamp(self):
        self.stamp.parent.mkdir(parents=True, exist_ok=True)
        self.stamp.write_text('{"pid": null, "parent": null, "code": "%s"}' % self.windows.keys_code_id(self.code),
                              encoding="utf-8")
        keys = self.process(None)
        self.rewrite(self.keys_py, "keys v1")
        started, run = self.ensure(keys)
        self.assertTrue(started)
        keys.terminate.assert_called_once()

    def test_only_the_copy_that_holds_the_mutex_stamps_and_it_reads_its_code_first(self):
        import ast
        from desktop.windows.hotkeys import keys as K
        source = Path(K.__file__).read_text(encoding="utf-8")
        run = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "run")
        body = ast.get_source_segment(source, run)
        read = body.index("code = code_id()")
        mutex, leave, stamp = body.index("CreateMutexW"), body.index("return", body.index("CreateMutexW")), \
            body.index("stamp_code(code)")
        self.assertLess(read, mutex, "the code is read as this copy starts")
        self.assertLess(mutex, leave)
        self.assertLess(leave, stamp, "a second copy leaves before it could overwrite the running copy's stamp")


if __name__ == "__main__":
    unittest.main()
