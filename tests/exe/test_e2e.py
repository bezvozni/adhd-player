"""The parts of the end-to-end volume harness (tests/exe/e2e.py) that need no Windows, checked anywhere: the tones
and the answers the page gets in place of the worker's, the reading of Windows' own events, what counts as heard,
the timeline of every change and the checks on it, the known marks of the cases, the observer's lines with a
stand-in pycaw, the script the page runs, and that the browser starts with its sound on. The harness can only run
on the Windows runner, so whatever can be caught before that run is caught here."""
import base64
import ctypes
import inspect
import io
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from tests.exe import e2e, volume_observer
from tests.exe import test_volume_e2e_live as cases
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

    def test_a_reading_without_its_db_takes_the_db_of_its_scalar(self):
        log = e2e.WindowsLog(self.path)
        self.write(line("start", 10.0, -10.509, 0.5), line("event", 11.0, None, 0.52),
                   line("event", 12.0, -9.343, 0.54), line("event", 13.0, None, 0.53), line("event", 14.0, None, 0.9),
                   line("event", 15.0, None, 0.5))
        changes = dict(log.db_changes())
        self.assertAlmostEqual(changes[11.0], -9.926, places=3)       # between 0.50 and 0.54, on a straight line
        self.assertAlmostEqual(changes[13.0], -9.6345, places=3)
        self.assertIsNone(changes[14.0])                              # nothing known near 0.9
        self.assertEqual(changes[15.0], -10.509)                      # 0.5 was seen with its dB

    def test_the_audio_session_of_a_program_after_a_moment(self):
        log = e2e.WindowsLog(self.path)
        edge_on = [{"pid": 7, "process": "msedge.exe", "active": True}]
        self.write({"kind": "sessions", "t": 10.0, "sessions": edge_on},
                   {"kind": "sessions", "t": 15.0, "sessions": [{"pid": 7, "process": "msedge.exe", "active": False}]},
                   {"kind": "sessions", "t": 20.0, "error": "COMError"},
                   {"kind": "sessions", "t": 25.0, "sessions": [{"pid": 0, "process": None, "active": False}] + edge_on})
        self.assertEqual(log.session("msedge.exe", 9.0)["t"], 10.0)
        self.assertEqual(log.session("msedge.exe", 11.0)["t"], 25.0)
        self.assertIsNone(log.session("msedge.exe", 26.0))


class FakePage:
    def __init__(self, volume, during=None):
        self.volume, self.during = volume, during

    def playing(self):
        if self.during:
            self.during()
        return {"audio": {"volume": self.volume, "muted": False, "position": 1.0, "src": ""},
                "now": int(time.time() * 1000)}

    def state(self, since):
        return dict(self.playing(), log=[])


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


T0 = 1_000_000.0       # a moment on the test's clock for the made-up timelines, in seconds


def linked():
    """A ClockLink for a page whose clock is the test's own: one read 0.1 ms long."""
    link = e2e.ClockLink()
    link.add(T0, T0 * 1000, T0 + 0.0001)
    return link


def walk(steps, every, windows_step, gain_step, lag, windows=-20.0, gain=-6.0):
    """Windows' changes and the page's log for a volume that moves in `steps` steps, one every `every` s: Windows by
    `windows_step` dB at each step, and the gain by `gain_step` dB `lag` s later (a negative lag: earlier). The element
    sounds from the start."""
    changes, log = [(T0, windows)], [[T0 * 1000, 1, 10 ** (gain / 20), False, True]]
    for k in range(1, steps + 1):
        at = T0 + every * k
        windows += windows_step
        gain += gain_step
        changes.append((at, windows))
        if gain_step:
            log.append([round((at + lag) * 1000), 1, 10 ** (gain / 20), False, True])
    return changes, sorted(log)


class Timelines(unittest.TestCase):
    """What was heard at every change, from Windows' events and the page's log on two clocks (e2e.heard_timeline)."""

    def test_a_page_read_bounds_the_offset_of_its_clock(self):
        link = e2e.ClockLink()
        self.assertIn("not linked", link.describe())
        link.add(100.000, 99_990, 100.004)            # the page's clock is about 10 ms behind, give or take the read
        self.assertAlmostEqual(link.offset(), 0.0115, places=6)
        self.assertAlmostEqual(link.slack(), 0.003, places=6)
        link.add(100.500, 100_490, 100.501)           # a tighter read narrows it
        self.assertAlmostEqual(link.offset(), 0.010, places=6)
        self.assertAlmostEqual(link.slack(), 0.0015, places=6)
        self.assertAlmostEqual(link.to_clock(100_000), 100.0105, places=6)
        self.assertEqual(link.restarts, 0)
        link.add(101.0, 100_900, 101.001)             # someone set a clock: the bounds start again
        self.assertEqual(link.restarts, 1)
        self.assertAlmostEqual(link.offset(), 0.100, places=6)
        self.assertIn("1 restarts", link.describe())

    def test_heard_is_windows_plus_the_loudest_element_that_sounds(self):
        link = linked()
        windows = [(T0 - 5, -10.0), (T0 + 2, -9.0), (T0 + 4, None)]
        log = [[(T0 - 9) * 1000, 1, 1.0, False, False],            # made, silent
               [(T0 - 8) * 1000, 1, 0.5, False, False],
               [(T0 + 1) * 1000, 1, 0.5, False, True],             # starts to sound
               [(T0 + 1.5) * 1000, 2, 0.25, False, True],          # a second, quieter element
               [(T0 + 3) * 1000, 1, 0.5, True, True],              # the first one is muted
               [(T0 + 5) * 1000, 2, 0.25, False, False]]           # the second one stops
        segments = e2e.heard_timeline(windows, log, link, T0, T0 + 6)
        self.assertEqual([round(a - T0, 1) for a, _, _ in segments], [0, 1, 1.5, 2, 3, 4, 5])
        heard = [h for _, _, h in segments]
        self.assertIsNone(heard[0])
        self.assertAlmostEqual(heard[1], -10 - 6.0206, places=3)
        self.assertAlmostEqual(heard[2], -10 - 6.0206, places=3)   # the louder of the two
        self.assertAlmostEqual(heard[3], -9 - 6.0206, places=3)
        self.assertAlmostEqual(heard[4], -9 - 12.0412, places=3)
        self.assertTrue(math.isnan(heard[5]))                       # Windows' dB is not known
        self.assertIsNone(heard[6])
        self.assertAlmostEqual(segments[-1][1], T0 + 6)

    def test_a_20_ms_wrong_order_up_step_is_caught(self):
        # Windows goes up 0.5 dB and the gain comes down 0.5 dB 20 ms later, 20 times: louder for 20 ms each time.
        # A sample every few tens of milliseconds caught this only by chance (the review's probe3).
        windows, log = walk(20, 0.5, +0.5, -0.5, lag=0.020)
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 11)
        shortest = linked().slack() + e2e.Ear.CALLBACK_S
        louder = e2e.above_the_level(segments, [(T0, -26.0)], [], shortest)
        self.assertEqual(len(louder), 20)
        self.assertTrue(all(abs(most - 0.45) < 0.01 and 0.019 < end - start < 0.021 for start, end, most in louder))
        problems = e2e.return_problems(segments, -26.0, T0, shortest)
        self.assertEqual(sum(p.startswith("louder") for p in problems), 20)

    def test_the_right_order_and_a_moment_too_short_to_order_pass(self):
        shortest = linked().slack() + e2e.Ear.CALLBACK_S
        for lag in (-0.020, 0.0005):                 # the gain first; or Windows first by half a millisecond
            with self.subTest(lag=lag):
                windows, log = walk(20, 0.5, +0.5, -0.5, lag=lag)
                segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 11)
                self.assertEqual(e2e.above_the_level(segments, [(T0, -26.0)], [], shortest), [])
                self.assertEqual(e2e.return_problems(segments, -26.0, T0, shortest), [])

    def test_a_return_whose_gain_never_makes_up_is_quieter_and_fails(self):
        # The review's probe2: Windows walks down 0.5 dB every 0.5 s and the gain stays where it is, so what is heard
        # falls from -15 to -20 dB. The old check only looked for louder and passed it.
        windows, log = walk(10, 0.5, -0.5, 0.0, lag=0, windows=-3.0, gain=-12.0)
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 6)
        problems = e2e.return_problems(segments, -15.0, T0, 0.006)
        self.assertTrue(any(p.startswith("quieter for good") for p in problems), problems)
        self.assertTrue(any(p.startswith("a dip deeper than a step") for p in problems), problems)
        self.assertFalse(any(p.startswith("louder") for p in problems), problems)

    def test_a_return_that_makes_up_for_every_step_with_the_drain_passes(self):
        windows, log = walk(10, 0.5, -0.5, +0.5, lag=0.030, windows=-3.0, gain=-12.0)
        drain, at = 10 ** (-e2e.DRAIN_STEP_DB / 20), round((T0 + 4.2) * 1000)     # one drain step at 4.2 s
        log = [[ms, n, volume * drain if ms >= at else volume, muted, on] for ms, n, volume, muted, on in log]
        log = sorted(log + [[at, 1, 10 ** (-8.0 / 20) * drain, False, True]])
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 6)
        self.assertEqual(e2e.return_problems(segments, -15.0, T0, 0.006), [])

    def test_a_dip_that_lasts_is_quieter_for_good(self):
        # Windows steps down and the gain makes up only 1.5 s later, every time.
        windows, log = walk(3, 2.0, -0.5, +0.5, lag=1.5, windows=-3.0, gain=-12.0)
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 8)
        problems = e2e.return_problems(segments, -15.0, T0, 0.006)
        self.assertEqual([p.split(":")[0] for p in problems], ["quieter for good"] * 3)

    def test_the_listeners_own_raise_and_the_level_in_force(self):
        windows = [(T0, -10.0), (T0 + 1, -6.0), (T0 + 10, -5.0)]
        log = [[T0 * 1000, 1, 1.0, False, True]]
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 12)
        levels = [(T0, -10.0), (T0 + 9, -6.0)]
        # The raise to -6 is the listener's until it settles; afterwards -6 is the level. The step to -5 at 10 s is not.
        found = e2e.above_the_level(segments, levels, [(T0 + 0.9, T0 + 8)], 0.006)
        self.assertEqual([(round(a - T0, 1), round(b - T0, 1), round(m, 2)) for a, b, m in found], [(10, 12, 0.95)])
        self.assertEqual(e2e.level_in_force(levels, T0 + 2, T0 + 3), -6.0)   # errs toward the higher reading
        self.assertIsNone(e2e.level_in_force([], T0, T0 + 1))


class FakeEar:
    """An Ear for assert_the_return_keeps_heard_steady: Windows at 80% when asked first and at 50% afterwards, and a
    made-up timeline of the return from wherever the check starts."""

    def __init__(self, gain_step):
        self.gain_step, self.asked, self.link = gain_step, 0, linked()

    def windows(self):
        self.asked += 1
        return {"scalar": 0.8, "db": -3.0} if self.asked == 1 else {"scalar": 0.5, "db": -8.0}

    def heard(self):
        return -15.0

    def shortest(self):
        return 0.006

    def segments(self, since):
        windows, log = walk(10, 0.5, -0.5, self.gain_step, lag=0.03, windows=-3.0, gain=-12.0)
        moved = [(t - T0 + since, db) for t, db in windows]
        log = [[round(((ms / 1000) - T0 + since) * 1000)] + rest for ms, *rest in log]
        return e2e.heard_timeline(moved, log, self.link, since, since + 6)


class FakeObserver:
    def events(self, since, until=None):
        return []

    def poll(self):
        return []


class TheReturnCheck(unittest.TestCase):
    def check(self, gain_step):
        case = cases.VolumeRules("test_f1_the_return_from_above_keeps_what_is_heard_steady")
        case.timeline, case.observer, case.ear = e2e.Timeline("offline"), FakeObserver(), FakeEar(gain_step)
        case.assert_the_return_keeps_heard_steady(seconds=5)

    def test_a_gain_that_never_makes_up_fails_the_return(self):
        with self.assertRaises(AssertionError) as caught:
            self.check(0.0)
        self.assertIn("the return to 50% was heard: ", str(caught.exception))
        self.assertIn("quieter for good", str(caught.exception))

    def test_a_gain_that_makes_up_passes(self):
        self.check(+0.5)


class KnownMarks(unittest.TestCase):
    """Every case marked as known names its issue and the words of a rule that its own assertion carries."""

    def test_every_mark_names_a_rule_its_case_asserts(self):
        rules = {value: name for name, value in vars(cases).items() if name.endswith("_RULE")}
        marked = {name: method for name, method in vars(cases.VolumeRules).items() if getattr(method, "known", None)}
        self.assertEqual(len(marked), 7)
        for name, method in marked.items():
            with self.subTest(case=name):
                issue, rule = method.known
                self.assertIn(issue, (285, 286))
                self.assertIn(rule, rules)
                body = inspect.getsource(method.__wrapped__).split("def ", 1)[1]
                self.assertIn(rules[rule], body)
                self.assertTrue(method.__unittest_expecting_failure__)
                self.assertTrue(hasattr(method, "start"))     # the mark keeps the case's starting state

    def test_no_case_uses_unittests_own_mark(self):
        source = (ROOT / "tests" / "exe" / "test_volume_e2e_live.py").read_text(encoding="utf-8")
        self.assertNotIn("unittest.expectedFailure", source)


class PageScript(unittest.TestCase):
    """The script the harness puts into the page (e2e.EAR), run under Node with a stand-in for the browser's media
    elements."""

    HARNESS = r"""
class HTMLMediaElement {
  constructor() { this._volume = 1; this._muted = false; this.paused = true; this.ended = false; this.readyState = 0;
                  this.currentTime = 0; this.currentSrc = ''; this.listeners = {}; }
  addEventListener(type, f) { (this.listeners[type] ||= []).push(f); }
  fire(type) { for (const f of this.listeners[type] || []) f(); }
}
Object.defineProperty(HTMLMediaElement.prototype, 'volume', { configurable: true, enumerable: true,
  get() { return this._volume; },
  set(v) { if (!(v >= 0 && v <= 1)) throw new RangeError('IndexSizeError'); this._volume = v; } });
Object.defineProperty(HTMLMediaElement.prototype, 'muted', { configurable: true, enumerable: true,
  get() { return this._muted; }, set(v) { this._muted = !!v; } });
globalThis.window = globalThis;
globalThis.HTMLMediaElement = HTMLMediaElement;
window.Audio = class Audio extends HTMLMediaElement {};
let now = 1000;
Date.now = () => now;
(0, eval)(EAR);
(0, eval)(EAR);                                    // a second run of the script changes nothing
const a = new window.Audio();
now = 1001; a.volume = 0.5;
now = 1002; a.paused = false; a.readyState = 4; a.fire('playing');
now = 1003; try { a.volume = 2; } catch (e) {}
now = 1004; a.muted = true;
now = 1005; const sounding = window.__e2e.state(0);
now = 1006; a.paused = true; a.fire('pause'); a.fire('pause');
const other = new HTMLMediaElement();              // an element the page did not make with new Audio()
now = 1007; other.volume = 0.25;
console.log(JSON.stringify({ log: window.__e2e.state(0).log, tail: window.__e2e.state(4), sounding,
                             playing: window.__e2e.playing() }));
"""

    def test_every_change_of_an_element_is_logged_on_the_pages_clock(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("no Node here")
        script = "const EAR = %s;\n%s" % (json.dumps(e2e.EAR), self.HARNESS)
        done = subprocess.run([node, "-"], input=script, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["log"], [[1000, 1, 1, False, False], [1001, 1, 0.5, False, False],
                                      [1002, 1, 0.5, False, True], [1004, 1, 0.5, True, True],
                                      [1006, 1, 0.5, True, False], [1007, 2, 0.25, False, False]])
        self.assertEqual(out["tail"]["log"], out["log"][4:])
        self.assertEqual((out["tail"]["now"], out["tail"]["total"]), (1007, 6))
        self.assertEqual(out["sounding"]["audio"], {"volume": 0.5, "muted": True, "position": 0, "src": ""})
        self.assertEqual(out["sounding"]["now"], 1005)
        self.assertEqual((out["playing"]["audio"], out["playing"]["log"]), (None, []))


class ObserverLines(unittest.TestCase):
    """volume_observer.main() against a stand-in pycaw, comtypes and psutil: the lines carry what the harness reads
    (WindowsLog, Ear, why() and the runner check)."""

    def test_the_lines_carry_the_keys_the_harness_reads(self):
        guid = (ctypes.c_ubyte * 16)()

        class Endpoint:
            reads = 0

            def RegisterControlChangeNotify(self, callback):
                callback.on_notify(0.6, False, ctypes.pointer(guid), 2, None)

            def state(self):
                return (-7.746, 0.6) if self.reads < 2 else (-7.249, 0.62)

            def GetMasterVolumeLevel(self):
                return self.state()[0]

            def GetMasterVolumeLevelScalar(self):
                return self.state()[1]

            def GetMute(self):
                self.reads += 1
                return 0

            def GetVolumeRange(self):
                return (-96.0, 0.0, 0.5)

            def GetVolumeStepInfo(self):
                return (30, 51)

            def QueryHardwareSupport(self):
                return 7

        device = types.SimpleNamespace(id="{stand-in}", FriendlyName="Speakers (stand-in)", EndpointVolume=Endpoint())
        session = types.SimpleNamespace(ProcessId=42, Process=types.SimpleNamespace(name=lambda: "msedge.exe"), State=1)
        utilities = types.SimpleNamespace(GetSpeakers=lambda: device, GetAllSessions=lambda: [session])
        stand_ins = {"comtypes": types.SimpleNamespace(CoInitializeEx=lambda flags: None, COINIT_MULTITHREADED=0),
                     "psutil": types.SimpleNamespace(pid_exists=lambda pid: False),
                     "pycaw": types.ModuleType("pycaw"),
                     "pycaw.callbacks": types.SimpleNamespace(AudioEndpointVolumeCallback=object),
                     "pycaw.pycaw": types.SimpleNamespace(AudioUtilities=utilities)}
        had_flags = hasattr(sys, "coinit_flags")
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(sys.modules, stand_ins), \
                mock.patch.object(volume_observer, "apartment", return_value="MTA"), \
                mock.patch.object(volume_observer, "SESSIONS_EVERY_S", 3600):
            out = Path(folder) / "e2e-windows.log"
            before = volume_observer.clock()
            self.assertEqual(volume_observer.main(str(out), 999999), 0)
            log = e2e.WindowsLog(out)
            log.offset = 0
            lines = log.poll()
        if not had_flags:
            del sys.coinit_flags
        kinds = {line["kind"]: line for line in reversed(lines)}
        self.assertEqual(set(kinds), {"start", "event", "read", "sessions"})
        self.assertTrue(all(before <= line["t"] <= before + 30 for line in lines))
        self.assertLessEqual({"db", "scalar", "muted", "range", "steps", "apartment", "name", "device"},
                             set(kinds["start"]))
        self.assertEqual((kinds["start"]["range"], kinds["start"]["apartment"]), ([-96.0, 0.0, 0.5], "MTA"))
        self.assertEqual(set(kinds["event"]), {"kind", "t", "scalar", "muted", "db", "null_context", "context"})
        self.assertEqual((kinds["event"]["db"], kinds["event"]["null_context"]), (-7.746, True))
        self.assertEqual((kinds["read"]["db"], kinds["read"]["scalar"]), (-7.249, 0.62))
        self.assertEqual(log.latest()["scalar"], 0.62)
        self.assertIsNotNone(log.session("msedge.exe", before))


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
