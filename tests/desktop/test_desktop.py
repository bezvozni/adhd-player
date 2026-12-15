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
            if rel.parts[0] == "desktop" or rel.name.startswith("test_") or rel.parts[:2] == ("tests", "exe"):
                continue                    # tests/exe drives Windows itself, on purpose (ADR-0007)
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
        ahk = SimpleNamespace(info={"name": "AutoHotkey64.exe", "cmdline": ["ahk.exe", "D:/x/hotkeys/two-keys.ahk"]},
                              terminate=Mock())
        keys = SimpleNamespace(info={"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)]},
                               terminate=Mock())
        import psutil
        with patch.object(psutil, "process_iter", return_value=[ahk]), patch.object(windows.subprocess, "Popen") as run:
            self.assertTrue(windows.ensure_hotkeys(lambda *_: None))
        ahk.terminate.assert_called_once()
        self.assertEqual(run.call_args.args[0][-1], str(windows.KEYS_SCRIPT))
        with patch.object(psutil, "process_iter", return_value=[keys]), patch.object(windows.subprocess, "Popen") as run:
            self.assertFalse(windows.ensure_hotkeys(lambda *_: None))
        run.assert_not_called()
        keys.terminate.assert_not_called()

    def test_keys_started_before_an_update_are_restarted(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from desktop import windows
        code_at = windows.keys_code_time()
        old = SimpleNamespace(info={"name": "pythonw.exe", "cmdline": ["pythonw.exe", "-B", str(windows.KEYS_SCRIPT)],
                                    "create_time": code_at - 600}, terminate=Mock(), wait=Mock())
        fresh = SimpleNamespace(info=dict(old.info, create_time=code_at + 5), terminate=Mock(), wait=Mock())
        import psutil
        with patch.object(psutil, "process_iter", return_value=[old]), patch.object(windows.subprocess, "Popen") as run:
            self.assertTrue(windows.ensure_hotkeys(lambda *_: None))
        old.terminate.assert_called_once()
        run.assert_called_once()
        with patch.object(psutil, "process_iter", return_value=[fresh]), patch.object(windows.subprocess, "Popen") as run:
            self.assertFalse(windows.ensure_hotkeys(lambda *_: None))
        fresh.terminate.assert_not_called()
        run.assert_not_called()

    @unittest.skipIf(sys.platform == "win32", "portable backend")
    def test_portable_backend_has_no_global_hotkeys(self):
        self.assertFalse(desktop.ensure_hotkeys(lambda *_: None))


if __name__ == "__main__":
    unittest.main()
