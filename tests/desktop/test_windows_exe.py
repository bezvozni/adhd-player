"""M58: the pieces of the Windows .exe build that can be checked on any OS (the build itself runs in CI on Windows)."""
import importlib.util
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
        self.assertNotIn("sentence-transformers", bundled)   # torch would make the exe ~1 GB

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
        self.assertLessEqual(int(budget.group(1)), 32)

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


if __name__ == "__main__":
    unittest.main()
