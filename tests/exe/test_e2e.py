"""The parts of the end-to-end volume harness (tests/exe/e2e.py) that need no Windows, checked anywhere: the tones
and the answers the page gets in place of the worker's, the reading of Windows' own events, what counts as heard,
and that the browser starts with its sound on. The harness can only run on the Windows runner, so whatever can be
caught before that run is caught here."""
import base64
import io
import json
import math
import re
import tempfile
import time
import unittest
import wave
from pathlib import Path

from tests.exe import e2e
from tests.paths import ROOT


class Tones(unittest.TestCase):
    def test_a_tone_is_a_wav_any_reader_takes(self):
        with wave.open(io.BytesIO(e2e.tone_wav(440, seconds=2))) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 1, 8000, 16000))

    def test_a_tone_is_steady_and_at_its_level(self):
        data = e2e.tone_wav(550, seconds=3)[44:]
        self.assertEqual(data[:8000], data[8000:16000])
        self.assertAlmostEqual((max(data) - 128) / 127, e2e.TONE_LEVEL, delta=0.01)


class Answers(unittest.TestCase):
    """What the page gets for /api/next, /api/track and /api/audio (the shapes of tests/visual/support/standin.mjs)."""

    def setUp(self):
        self.tracks = e2e.Tracks()

    def answer(self, path, range_header=None, **query):
        return self.tracks.answer(path, {k: [v] for k, v in query.items()}, range_header)

    def test_next_names_the_track_after_the_current_one(self):
        status, head, body = self.answer("/api/next")
        data = json.loads(body)
        self.assertEqual((status, head["Content-Type"], data["single_next"]), (200, "application/json", True))
        self.assertEqual([t["videoId"] for t in data["tracks"]], ["e2e-a"])
        self.assertEqual(data["tracks"][0]["audio_url"], "/api/audio?v=e2e-a")
        self.assertEqual(json.loads(self.answer("/api/next", v="e2e-a")[2])["tracks"][0]["videoId"], "e2e-b")
        self.assertEqual(json.loads(self.answer("/api/next", v="e2e-c")[2])["tracks"][0]["videoId"], "e2e-a")

    def test_audio_is_answered_by_range_a_chunk_at_a_time(self):
        whole = self.tracks.wav("e2e-a")
        status, head, body = self.answer("/api/audio", "bytes=0-", v="e2e-a")
        self.assertEqual((status, len(body)), (206, e2e.CHUNK))
        self.assertEqual(head["Content-Range"], f"bytes 0-{e2e.CHUNK - 1}/{len(whole)}")
        self.assertEqual(head["Content-Length"], str(e2e.CHUNK))
        status, head, body = self.answer("/api/audio", "bytes=100-199", v="e2e-a")
        self.assertEqual((status, body), (206, whole[100:200]))
        self.assertEqual(self.answer("/api/audio", "bytes=-10", v="e2e-a")[2], whole[-10:])
        status, head, body = self.answer("/api/audio", f"bytes={len(whole)}-", v="e2e-a")
        self.assertEqual((status, head["Content-Range"], body), (416, f"bytes */{len(whole)}", b""))
        status, head, body = self.answer("/api/audio", v="e2e-a")
        self.assertEqual((status, body, head["Accept-Ranges"]), (200, whole, "bytes"))

    def test_the_rest_answers_as_a_worker_would(self):
        self.assertEqual(self.answer("/api/track", v="e2e-a")[:1], (200,))
        self.assertEqual(self.answer("/api/audio", v="elsewhere")[0], 404)

    def test_a_paused_request_is_fulfilled_with_the_answer(self):
        sent = []
        page = e2e.Page.__new__(e2e.Page)
        page.tracks, page.served = self.tracks, []
        page.cdp = type("FakeCdp", (), {"send": lambda self, method, params: sent.append((method, params))})()
        page._paused({"requestId": "7", "request": {"url": "http://127.0.0.1:8791/api/audio?v=e2e-b",
                                                    "headers": {"Range": "bytes=0-99"}}})
        (method, params), = sent
        self.assertEqual((method, params["requestId"], params["responseCode"]), ("Fetch.fulfillRequest", "7", 206))
        self.assertEqual(base64.b64decode(params["body"]), self.tracks.wav("e2e-b")[:100])
        self.assertIn({"name": "Content-Type", "value": "audio/wav"}, params["responseHeaders"])
        self.assertEqual(page.served[0][1:], ["/api/audio?v=e2e-b", "bytes=0-99", 206])


def line(kind, t, db=None, scalar=0.5, **more):
    return dict({"kind": kind, "t": t, "db": db, "scalar": scalar, "muted": False}, **more)


class WindowsEvents(unittest.TestCase):
    """Reading volume_observer.py's lines."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "e2e-windows.log"
        self.write(line("event", 1.0, -3.0))           # from an earlier run: not this log's business

    def tearDown(self):
        self.folder.cleanup()

    def write(self, *lines, raw=""):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in lines) + raw)

    def test_only_new_and_whole_lines_are_read(self):
        log = e2e.WindowsLog(self.path)
        self.write(line("start", 10.0, -10.35), raw='{"kind": "event", "t": 11.0, "db": -9.0, "scal')
        self.assertEqual([x["t"] for x in log.poll()], [10.0])
        self.write(raw='ar": 0.6, "muted": false}\n')
        self.assertEqual([x["t"] for x in log.poll()], [10.0, 11.0])

    def test_the_reading_in_force_at_a_moment(self):
        log = e2e.WindowsLog(self.path)
        self.write(line("start", 10.0, -10.35), line("event", 11.0, None, 0.55), line("event", 11.01, -9.5, 0.56),
                   line("sessions", 11.5), line("read", 12.0, -8.0, 0.6))
        self.assertEqual(log.latest()["db"], -8.0)
        self.assertEqual(log.at(10.5)["db"], -10.35)
        self.assertIsNone(log.at(11.005)["db"])         # Windows moved on before the dB was read: no reading
        self.assertEqual(log.at(11.9)["db"], -9.5)
        self.assertIsNone(log.at(9.0))
        self.assertEqual([x["t"] for x in log.events(11.0, 11.005)], [11.0])
        self.assertEqual(log.wait_scalar(0.6, timeout=0)["t"], 12.0)
        self.assertIsNone(log.wait_scalar(0.9, timeout=0))


class FakePage:
    def __init__(self, volume, during=None):
        self.volume, self.during = volume, during

    def playing(self):
        if self.during:
            self.during()
        return {"audio": {"volume": self.volume, "muted": False, "position": 1.0, "src": ""}}


class Heard(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "e2e-windows.log"
        self.log = e2e.WindowsLog(self.path)
        self.add(-10.0, ago=1.0)

    def tearDown(self):
        self.folder.cleanup()

    def add(self, db, ago=0.0):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line("event", time.time() - ago, db)) + "\n")

    def test_heard_is_windows_plus_the_gain_of_the_element_that_plays(self):
        self.assertAlmostEqual(e2e.heard_db(-10.0, 0.5), -10.0 - 6.0206, places=3)
        ear = e2e.Ear(self.log, FakePage(10 ** (-12 / 20)), e2e.Timeline("t"), level_from="page")
        self.assertAlmostEqual(ear.heard(tries=1), -22.0, places=6)

    def test_a_reading_during_which_windows_moved_is_not_trusted(self):
        ear = e2e.Ear(self.log, FakePage(0.5, during=lambda: (time.sleep(0.05), self.add(-9.5))), e2e.Timeline("t"),
                      level_from="page")
        self.assertIsNone(ear.heard(tries=2))
        self.assertEqual(ear.timeline.items[-1]["what"], "heard")

    def test_a_tap_adds_a_third_of_what_is_left_and_never_passes_the_level(self):
        # The page's own volumeKey for -12 dB below a level of -10.35 dB ends at -16.357 dB (Alt+C rule).
        self.assertAlmostEqual(e2e.after_tap(-22.35, -10.35), -16.357, places=3)
        self.assertEqual(e2e.after_tap(-10.35, -10.35), -10.35)
        for gap in (0.1, 3, 12, 40):
            with self.subTest(gap=gap):
                self.assertLess(e2e.after_tap(-10 - gap, -10), -10 + 1e-9)
                self.assertGreater(e2e.after_tap(-10 - gap, -10), -10 - gap)


class Browser(unittest.TestCase):
    def test_the_browser_plays_aloud_as_the_exe_window_does(self):
        args = e2e.edge_args("msedge.exe", "profile", 9333)
        self.assertFalse([a for a in args if a.startswith(("--mute-audio", "--headless"))])
        shell = (ROOT / "desktop" / "windows" / "exe" / "Shell.cs").read_text(encoding="utf-8")
        flag = re.search(r'CoreWebView2EnvironmentOptions\("([^"]+)"\)', shell).group(1)
        self.assertIn(flag, args)
        self.assertIn("--remote-debugging-port=9333", args)
        self.assertIn("--user-data-dir=profile", args)

    def test_the_browser_window_stays_clear_of_the_neutral_window(self):
        source = (ROOT / "tests" / "exe" / "front_window.py").read_text(encoding="utf-8")
        x, y, w, h = map(int, re.search(r'"STATIC", title, 0x[0-9A-F]+, (\d+), (\d+), (\d+), (\d+)', source).groups())
        ex, ey, ew, eh = e2e.EDGE_WINDOW
        self.assertTrue(ex >= x + w or ex + ew <= x or ey >= y + h or ey + eh <= y)

    def test_the_seeded_store_is_the_one_the_page_reads(self):
        self.assertIn(f"const VOLUME_STORE='{e2e.VOLUME_STORE}'", (ROOT / "player.html").read_text(encoding="utf-8"))
        script = e2e.seed_script({"gainDb": -12, "ceilingDb": -10.35})
        stored = re.search(r"localStorage\.setItem\(\"[^\"]+\", (\".*?[^\\]\")\)", script).group(1)
        self.assertEqual(json.loads(json.loads(stored)), {"gainDb": -12, "ceilingDb": -10.35})

    def test_the_workflow_installs_the_websocket_client_the_exe_ships(self):
        pinned = re.search(r"^websocket-client==(\S+)$", (ROOT / "desktop" / "windows" / "exe" /
                                                         "runtime-requirements.txt").read_text(encoding="utf-8"), re.M)
        workflow = (ROOT / ".github" / "workflows" / "exe-live.yml").read_text(encoding="utf-8")
        self.assertIn("pip install --disable-pip-version-check websocket-client==" + pinned.group(1), workflow)


if __name__ == "__main__":
    unittest.main()
