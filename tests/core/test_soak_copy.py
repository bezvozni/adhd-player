"""A soak copy of the player (#617): a copy of the player folder that a robot drives beside the live player (#627).
Its port comes from the environment, and its worker starts none of the jobs that reach the listener's accounts,
Drive, updates, keys or Windows volume. Platform feedback is pinned in tests/core/test_feedback.py."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import player_paths
import worker
from tests.paths import ROOT


def paths_in(env):
    """player_paths loaded fresh in a child with this environment: (exit code, its output)."""
    child = {k: v for k, v in os.environ.items() if not k.startswith("ADHD_SOAK")}
    child.update(env)
    done = subprocess.run([sys.executable, "-B", "-c", "import player_paths as p; print(p.SOAK, p.PORT, p.PLAYER_URL)"],
                          cwd=ROOT, env=child, capture_output=True, text=True, timeout=60)
    return done.returncode, (done.stdout + done.stderr).strip()


class SoakPort(unittest.TestCase):
    def test_a_soak_copy_takes_its_own_port(self):
        self.assertEqual(paths_in({"ADHD_SOAK": "1", "ADHD_SOAK_PORT": "8801"}),
                         (0, "True 8801 http://127.0.0.1:8801/"))

    def test_the_live_player_keeps_its_port_whatever_a_soak_port_says(self):
        self.assertEqual(paths_in({"ADHD_SOAK_PORT": "8801"}), (0, f"False {player_paths.PORT} {player_paths.PLAYER_URL}"))

    def test_a_soak_copy_without_a_port_of_its_own_refuses_to_start(self):
        for port in ("", "8791", "80", "99999", "x"):
            with self.subTest(port=port):
                code, out = paths_in({"ADHD_SOAK": "1", "ADHD_SOAK_PORT": port})
                self.assertNotEqual(code, 0)
                self.assertIn("a soak copy needs ADHD_SOAK_PORT", out)


class SoakWorker(unittest.TestCase):
    def started(self, soak):
        import server
        names = []
        with patch.object(player_paths, "SOAK", soak), patch.object(worker, "_start_volume_owner"), \
                patch.object(server, "open_server", return_value=None), \
                patch.object(worker, "_thread", side_effect=lambda target, name=None, args=(): names.append(
                    name or getattr(target, "__name__", "?"))):
            worker._start_background_jobs(0.0)
        return names

    def test_a_soak_copy_starts_only_the_server_and_what_playback_needs(self):
        self.assertEqual(self.started(True), ["serve", "music-source-history", "music-ffmpeg"])

    def test_the_live_worker_still_starts_every_job(self):
        live = self.started(False)
        for job in ("music-source-feeds", "music-recommendation-archive", "music-audio-reserve", "music-catalog"):
            self.assertIn(job, live)

    def test_a_soak_copy_never_gets_the_windows_volume(self):
        from volume import owner
        for soak, expected in ((True, {"endpoint_factory": None}), (False, {})):
            with self.subTest(soak=soak), patch.object(player_paths, "SOAK", soak), \
                    patch.object(owner, "start") as start:
                worker._start_volume_owner()
                self.assertEqual(start.call_args.kwargs, expected)

    def test_a_soak_copy_neither_updates_nor_starts_the_keys(self):
        source = (ROOT / "worker.py").read_text(encoding="utf-8")
        run = source[source.index("def run():"):source.index("VTYPE_RETRY_S")]
        lines = run.splitlines()
        watch = next(i for i, line in enumerate(lines) if "updates.watch()" in line)
        self.assertIn("if not player_paths.SOAK:", lines[watch - 1], "updates.watch() runs only outside a soak copy")
        self.assertLess(run.index("if player_paths.SOAK:"), run.index("check_keys = _keys_watch()"))


if __name__ == "__main__":
    unittest.main()
