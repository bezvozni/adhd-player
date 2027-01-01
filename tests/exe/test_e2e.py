"""The parts of the end-to-end volume harness (tests/exe/e2e.py) that need no Windows, checked anywhere: the tones
and the answers the page gets in place of the worker's, the reading of Windows' own events, what counts as heard,
the timeline of every change and the checks on it, the known marks of the cases, the observer's lines with a
stand-in pycaw, the script the page runs, that the browser starts with its sound on, how the page is opened, what a
slow or late opening says and that it reaches the job log, and that every start of the exe installs nothing. The
harness can only run on the Windows runner, so whatever can be caught before that run is caught here."""
import base64
import contextlib
import ctypes
import importlib.util
import inspect
import io
import itertools
import json
import math
import os
import queue
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.exe import e2e, live, test_volume_live, volume_observer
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

    def test_a_failure_message_lists_the_re_reads_with_the_events(self):
        # A re-read is a point of the timeline as an event is: the report of the f1 failure listed the events alone.
        log = e2e.WindowsLog(self.path)
        self.write(line("start", 10.0, -10.0), line("event", 11.0, -10.5, 0.48, null_context=False),
                   line("read", 11.2, -11.0, 0.46), line("sessions", 11.5),
                   *[line("event", 12.0 + n, -11.0 - n, 0.45, null_context=False) for n in range(12)])
        seen = log.seen(10.5)
        self.assertEqual(len(seen), 12)
        self.assertEqual(seen[-1], {"kind": "event", "t": 23.0, "scalar": 0.45, "db": -22.0, "null_context": False})
        self.assertEqual([(x["kind"], x["t"]) for x in log.seen(10.5, last=14)[:2]], [("event", 11.0), ("read", 11.2)])
        self.assertEqual(log.seen(10.5, last=14)[1], {"kind": "read", "t": 11.2, "scalar": 0.46, "db": -11.0})
        self.assertEqual(log.seen(11.1, last=1), [seen[-1]])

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

    def own_volume(self):
        return {"ceilingDb": -10.0, "gainDb": -12.0, "lastDb": -10.0, "lastLevel": None}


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

    def test_every_read_of_the_page_reads_the_level_and_a_wait_reads_four_times_a_second(self):
        ear = e2e.Ear(self.log, FakePage(0.5), e2e.Timeline("t"), level_from="page")
        ear.heard(tries=1)
        self.assertEqual([v for _, v in ear.levels], [-10.0])
        ear.wait(0.6)
        self.assertGreaterEqual(len(ear.levels), 3)
        times = [t for t, _ in ear.levels]
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), e2e.LEVEL_GAP_S)
        self.assertEqual([item["what"] for item in ear.timeline.items], ["heard"])   # the reads note nothing

    def test_a_reading_during_which_windows_moved_is_not_trusted(self):
        ear = e2e.Ear(self.log, FakePage(0.5, during=lambda: (time.sleep(0.05), self.add(-9.5))), e2e.Timeline("t"),
                      level_from="page")
        self.assertIsNone(ear.heard(tries=2))
        self.assertEqual(ear.timeline.items[-1]["what"], "heard")

    def test_a_tap_adds_a_third_of_what_is_left_and_never_passes_the_level(self):
        # The page's own volumeKey for -12 dB below a level of -10.35 dB ends at -16.357 dB (Alt+C rule).
        self.assertAlmostEqual(e2e.after_tap(-22.35, -10.35), -16.357, places=3)
        for gap in (1.1, 3, 12, 40):
            with self.subTest(gap=gap):
                self.assertLess(e2e.after_tap(-10 - gap, -10), -10 + 1e-9)
                self.assertGreater(e2e.after_tap(-10 - gap, -10), -10 - gap)
        # A third under 1 dB goes all the way to the level (#354).
        self.assertEqual(e2e.after_tap(-12.0, -10.0), -10.0)

    def test_a_tap_at_the_level_raises_it_toward_the_top(self):
        # The owner 2026-12-31 (#354): at the level, a third of what is left up to Windows 100% at full gain (0 dB);
        # at the top nothing.
        self.assertAlmostEqual(e2e.after_tap(-16.0, -16.0), -7.1509, places=3)
        self.assertEqual(e2e.after_tap(-0.4, -0.4), 0.0)
        self.assertEqual(e2e.after_tap(0.0, 0.0), 0.0)
        # Within 1 dB of the level counts as at it (#354): the third toward the top from where it is heard.
        self.assertAlmostEqual(e2e.after_tap(-16.5, -16.0), e2e.after_tap(-16.5, 0.0), places=9)
        self.assertGreater(e2e.after_tap(-16.5, -16.0), -16.0)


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


def with_drain(log, times):
    """The page's log with a drain step at each of `times` (seconds after T0): the gain DRAIN_STEP_DB lower from then
    on, as the page's drain would make it."""
    step, marks = 10 ** (-e2e.DRAIN_STEP_DB / 20), [round((T0 + t) * 1000) for t in times]
    out = [[ms, n, volume * step ** sum(ms >= m for m in marks), muted, on] for ms, n, volume, muted, on in log]
    for m in marks:
        ms, n, volume, muted, on = max((line for line in log if line[0] <= m), key=lambda line: line[0])
        out.append([m, n, volume * step ** sum(m >= x for x in marks), muted, on])
    return sorted(out)


def stepping_page(step, lag, reads_every=0.4):
    """The review's probe_clock: Windows' changes, the page's log and a ClockLink for a return from below in today's
    order (the gain down 0.5 dB first, Windows up 0.5 dB `lag` s later, every 2 s), while the page's clock steps
    `step` s behind the test's clock 20 s in. The page is read every `reads_every` s, 2 ms long; each read takes the
    lines written by then, as Ear.look does."""
    def page_ms(t):
        return math.floor((t - (step if t >= T0 + 20 else 0.0)) * 1000)

    written, windows, db, gain = [(T0, [page_ms(T0), 1, 1.0, False, True])], [(T0, -20.0)], -20.0, 0.0
    for k in range(1, 15):
        at = T0 + 2 * k
        gain -= 0.5
        written.append((at, [page_ms(at), 1, 10 ** (gain / 20), False, True]))
        db += 0.5
        windows.append((at + lag, db))
    link, t = e2e.ClockLink(), T0 - 0.2
    while t < T0 + 31:
        now = t + 0.001
        link.add(t, page_ms(now), t + 0.002, total=sum(1 for at, _ in written if at <= now))
        t += reads_every
    return windows, [line for _, line in written], link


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
        self.assertIn("the largest moved it 90.0 ms", link.describe())

    def test_each_line_is_mapped_with_the_reads_around_it(self):
        link = e2e.ClockLink()
        link.add(100.000, 99_990, 100.001, total=2)   # lines 0 and 1 were written before this read
        link.add(100.500, 100_490, 100.501, total=3)
        link.add(101.000, 100_900, 101.001, total=5)  # the page's clock stepped: a second part
        link.add(101.500, 101_400, 101.501, total=6)
        old, new = link.place(99_995, 0), link.place(101_000, 5)
        self.assertAlmostEqual(old[0], 100.0055, places=4)      # the offset of its own time, not the newest one
        self.assertAlmostEqual(new[0], 101.1005, places=4)
        self.assertAlmostEqual(max(old[1], new[1]), 0.0015, places=6)
        # Line 3 or 4 was written between a read of each part: half way, and off by up to half the jump.
        t, slack = link.place(100_950, 3)
        self.assertAlmostEqual(t, 100.950 + 0.0005 + 0.055, places=4)
        self.assertGreater(slack, 0.045)
        self.assertAlmostEqual(link.worst_slack(6), slack, places=9)
        self.assertAlmostEqual(link.worst_slack(3), 0.0015, places=6)
        self.assertAlmostEqual(link.to_clock(101_000), link.place(101_000, 5)[0], places=9)   # no index: newest
        ear = e2e.Ear(None, None, None, level_from="page")
        ear.link, ear.page_log = link, [[0, 1, 1.0, False, True]] * 6
        self.assertAlmostEqual(ear.shortest(), slack + e2e.Ear.CALLBACK_S, places=9)       # the worst line counts

    def test_a_page_clock_that_steps_mid_case_keeps_the_right_order(self):
        # The review's probe_clock: Edge's Date.now() steps against the test's clock 20 s in (15.6 ms, a timer tick;
        # and 40 ms), and today's f2 step puts the gain first and Windows 4 ms later. One offset for every line made
        # each step before the jump look louder for the size of the jump, less 4 ms.
        for step in (0.0156, 0.040):
            with self.subTest(step=step):
                windows, log, link = stepping_page(step, 0.004)
                self.assertEqual(link.restarts, 1)
                segments = e2e.heard_timeline(windows, log, link, T0 + 0.5, T0 + 30)
                shortest = link.worst_slack(len(log)) + e2e.Ear.CALLBACK_S
                self.assertEqual(e2e.above_the_level(segments, [(T0, -20.0)], [], shortest), [])
                self.assertEqual(e2e.steady_problems(segments, -20.0, T0 + 0.5, shortest), [])

        class Newest:                                  # the old mapping, for contrast
            @staticmethod
            def to_clock(page_ms, index=None):
                return page_ms / 1000 + 0.0005 + link.offset()
        wrong = e2e.heard_timeline(windows, log, Newest, T0 + 0.5, T0 + 30)
        self.assertGreater(len(e2e.above_the_level(wrong, [(T0, -20.0)], [], shortest)), 5)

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
        problems = e2e.steady_problems(segments, -26.0, T0, shortest)
        self.assertEqual(sum(p.startswith("louder") for p in problems), 20)

    def test_the_right_order_and_a_moment_too_short_to_order_pass(self):
        shortest = linked().slack() + e2e.Ear.CALLBACK_S
        for lag in (-0.020, 0.0005):                 # the gain first; or Windows first by half a millisecond
            with self.subTest(lag=lag):
                windows, log = walk(20, 0.5, +0.5, -0.5, lag=lag)
                segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 11)
                self.assertEqual(e2e.above_the_level(segments, [(T0, -26.0)], [], shortest), [])
                self.assertEqual(e2e.steady_problems(segments, -26.0, T0, shortest), [])

    def test_a_windows_walk_the_gain_never_makes_up_is_quieter_and_fails(self):
        # The review's probe2: Windows walks down 0.5 dB every 0.5 s and the gain stays where it is, so what is heard
        # falls from -15 to -20 dB. The old check only looked for louder and passed it.
        windows, log = walk(10, 0.5, -0.5, 0.0, lag=0, windows=-3.0, gain=-12.0)
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 6)
        problems = e2e.steady_problems(segments, -15.0, T0, 0.006)
        self.assertTrue(any(p.startswith("quieter for good") for p in problems), problems)
        self.assertTrue(any(p.startswith("a deep dip") for p in problems), problems)
        self.assertFalse(any(p.startswith("louder") for p in problems), problems)

    def test_a_walk_made_up_for_at_every_step_with_the_drain_passes(self):
        # 30 s of Windows steps, one every 2 s, each made up by the gain, and three drain steps: 0.13 dB in all, more than the 0.1 dB margin, so
        # only the drain's own allowance lets it pass.
        windows, log = walk(15, 2.0, -0.5, +0.5, lag=0.030, windows=-3.0, gain=-12.0)
        log = with_drain(log, (4.2, 14.2, 24.2))
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 30)
        self.assertAlmostEqual(segments[-1][2], -15.0 - 3 * e2e.DRAIN_STEP_DB, places=6)
        self.assertEqual(e2e.steady_problems(segments, -15.0, T0, 0.006), [])

    def test_a_loud_stretch_may_drain_every_two_and_a_half_seconds(self):
        # R2 (#583): heard 3 dB under Windows' 100% drains every 2.5 s, seven steps by 17.5 s (0.3 dB). The allowance
        # follows the flow's curve, so it passes; with the quiet interval of 20 s it would be quieter for good.
        windows, log = walk(0, 1.0, 0.0, 0.0, lag=0, windows=0.0, gain=-3.0)
        log = with_drain(log, [2.5 * k for k in range(1, 8)])
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 20)
        self.assertAlmostEqual(segments[-1][2], -3.0 - 7 * e2e.DRAIN_STEP_DB, places=6)
        self.assertEqual(e2e.drain_every_s(-3.0), 2.5)
        self.assertEqual(e2e.steady_problems(segments, -3.0, T0, 0.006), [])
        self.assertEqual(e2e.drain_every_s(-30.0), 20.0)
        # An endpoint whose 100% is -6 dB drains twice as often at the same heard level; one whose 100% is higher
        # is taken as 0 dB, which only makes the check more lenient.
        self.assertEqual(e2e.drain_every_s(-10.0, -6.0), 2.5)
        self.assertEqual(e2e.drain_every_s(-10.0), 5.0)
        self.assertEqual(e2e.drain_every_s(-10.0, 6.0), 5.0)
        with unittest.mock.patch.object(e2e, "drain_every_s", lambda heard, top=None: 20.0):
            problems = e2e.steady_problems(segments, -3.0, T0, 0.006)
        self.assertTrue(any(p.startswith("quieter for good") for p in problems), problems)

    def test_a_dip_that_lasts_is_quieter_for_good(self):
        # Windows steps down and the gain makes up only 1.5 s later, every time.
        windows, log = walk(3, 2.0, -0.5, +0.5, lag=1.5, windows=-3.0, gain=-12.0)
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 8)
        problems = e2e.steady_problems(segments, -15.0, T0, 0.006)
        self.assertEqual([p.split(":")[0] for p in problems], ["quieter for good"] * 3)

    def test_the_listeners_own_raise_is_left_out_until_it_settles(self):
        # The hand raises Windows to -6 dB at 1 s; the player makes it the level when the gesture settles at 5 s, and
        # the level is read four times a second. Louder than the old level from 1 s to 5 s is the listener's doing;
        # the step to -5 dB at 10 s is not.
        windows = [(T0, -10.0), (T0 + 1, -6.0), (T0 + 10, -5.0)]
        log = [[T0 * 1000, 1, 1.0, False, True]]
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 12)
        levels = [(T0 + k / 4, -10.0 if k < 20 else -6.0) for k in range(49)]
        found = e2e.above_the_level(segments, levels, [(T0 + 0.9, T0 + 8)], 0.006)
        self.assertEqual([(round(a - T0, 1), round(b - T0, 1), round(m, 2)) for a, b, m in found], [(10, 12, 0.95)])

    def test_the_level_in_force_is_the_last_reading_before(self):
        levels = [(T0, -10.0), (T0 + 2, None), (T0 + 2, -10.0), (T0 + 16, -6.0)]
        self.assertEqual(e2e.level_in_force(levels, T0 + 2.5, T0 + 3), -10.0)
        self.assertEqual(e2e.level_in_force(levels, T0 + 1, T0 + 2), -10.0)
        # Two reads within LEVEL_GAP_S: the level may have changed at any moment between them, so the higher counts.
        self.assertEqual(e2e.level_in_force([(T0, -10.0), (T0 + 0.3, -6.0)], T0 + 0.1, T0 + 0.3), -6.0)
        self.assertEqual(e2e.level_in_force([(T0 + 0.3, -6.0)], T0 + 0.1, T0 + 0.3), -6.0)
        self.assertEqual(e2e.level_in_force([(T0, -6.0), (T0 + 0.3, -10.0)], T0 + 0.1, T0 + 0.3), -6.0)
        self.assertIsNone(e2e.level_in_force([(T0 + 5, -6.0)], T0, T0 + 1))
        self.assertIsNone(e2e.level_in_force([], T0, T0 + 1))

    def test_the_level_in_force_changes_at_each_reading(self):
        windows, log = [(T0 - 1, -8.0)], [[(T0 - 2) * 1000, 1, 1.0, False, True]]
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 4)
        found = e2e.above_the_level(segments, [(T0 - 0.5, -10.0), (T0 + 2, -5.0)], [], 0.006)
        self.assertEqual([(round(a - T0, 1), round(b - T0, 1), round(m, 2)) for a, b, m in found], [(0, 2, 1.95)])

    def test_an_excess_before_a_later_higher_reading_is_found(self):
        # The review's probe_level: 2 dB too loud from 1 s to 3 s, while the level read -10 dB before and during it;
        # the listener's raise at 5 s makes -6 dB the level later. The old rule compared the stretch with the first
        # reading after it, -6 dB, and passed it.
        windows = [(T0 - 1, -10.0), (T0 + 1, -8.0), (T0 + 3, -10.0), (T0 + 5, -6.0)]
        log = [[(T0 - 2) * 1000, 1, 1.0, False, True]]
        segments = e2e.heard_timeline(windows, log, linked(), T0, T0 + 20)
        levels = [(T0 - 0.5, -10.0), (T0 + 2, -10.0), (T0 + 11.4, -6.0), (T0 + 16, -6.0)]
        found = e2e.above_the_level(segments, levels, [(T0 + 4.9, T0 + 11.5)], 0.006)
        self.assertEqual([(round(a - T0, 1), round(b - T0, 1), round(m, 2)) for a, b, m in found], [(1, 3, 1.95)])

    def test_where_the_steady_check_starts_is_what_was_heard_for_most_of_a_period(self):
        # The review's probe_first, as #285's up step would make it: the gain 0.5 dB down first and Windows 0.5 dB up
        # 300 ms later, every 2 s. The check starts 0.2 s into the first dip.
        windows, log, db, gain = [(T0 - 5, -20.0)], [[(T0 - 5) * 1000, 1, 1.0, False, True]], -20.0, 0.0
        for k in range(8):
            gain -= 0.5
            log.append([round((T0 + 2 * k) * 1000), 1, 10 ** (gain / 20), False, True])
            db += 0.5
            windows.append((T0 + 2 * k + 0.3, db))
        since = T0 + 0.2
        first = e2e.steady_before(e2e.heard_timeline(windows, log, linked(), since - e2e.PERIOD_S, since), since)
        self.assertAlmostEqual(first, -20.0, places=6)
        segments = e2e.heard_timeline(windows, log, linked(), since, T0 + 16)
        self.assertEqual(e2e.steady_problems(segments, first, since, 0.006), [])
        # One sample inside the dip, where the check used to start from, makes every later step 'louder'.
        self.assertTrue(e2e.steady_problems(segments, -20.5, since, 0.006)[0].startswith("louder"))

    def test_where_the_steady_check_starts_ignores_a_short_louder_moment_and_needs_sound(self):
        windows, log = [(T0 - 5, -20.0), (T0 - 1, -19.5), (T0 - 0.98, -20.0)], [[(T0 - 5) * 1000, 1, 1.0, False, True]]
        segments = e2e.heard_timeline(windows, log, linked(), T0 - 2, T0)
        self.assertAlmostEqual(e2e.steady_before(segments, T0), -20.0, places=6)   # not -19.5 from 20 ms
        silent = [[(T0 - 5) * 1000, 1, 1.0, False, True], [(T0 - 1.2) * 1000, 1, 1.0, False, False]]
        self.assertIsNone(e2e.steady_before(e2e.heard_timeline(windows, silent, linked(), T0 - 2, T0), T0))

    def test_the_share_in_which_what_was_heard_is_known(self):
        segments = [(T0, T0 + 6, -20.0), (T0 + 6, T0 + 8, None), (T0 + 8, T0 + 9, float("nan")),
                    (T0 + 9, T0 + 10, -20.0)]
        self.assertAlmostEqual(e2e.known_share(segments), 0.7)
        self.assertAlmostEqual(e2e.known_share(segments, [(T0 + 6, T0 + 8)]), 7 / 8)
        self.assertEqual(e2e.known_share([]), 0.0)

    def test_how_late_windows_called_the_observer_after_the_harness_own_sets(self):
        sets = [[52.0, 10.0, 10.001], [50.0, 10.15, 10.151], [50.0, 10.3, 10.301], [52.0, 10.45, 10.451],
                [50.0, 10.6, 10.601]]
        events = [{"t": 10.0012, "scalar": 0.52}, {"t": 10.1508, "scalar": 0.5}, {"t": 10.46, "scalar": 0.52},
                  {"t": 10.6007, "scalar": 0.5}, {"t": 10.7, "scalar": 0.52}]
        # The third set left 50% where it was: no event of its own, and it must not take the fifth set's.
        self.assertEqual([round(d, 4) for d in e2e.callback_delays(sets, events)], [0.0012, 0.0008, 0.01, 0.0007])
        ear = e2e.Ear(None, None, e2e.Timeline("t"), level_from="page", delays=[0.004, 0.001])
        self.assertAlmostEqual(ear.callback_s(), 0.008)
        self.assertAlmostEqual(ear.shortest(), 0.008)
        self.assertIn("at most 4.00 ms after the harness's own sets (2 measured)", ear.describe_clocks())
        self.assertAlmostEqual(e2e.Ear(None, None, None, level_from="page").callback_s(), e2e.Ear.CALLBACK_S)


class FakeEar:
    """An Ear for assert_windows_stays_and_only_the_drain_is_heard and tearDown: Windows at 80% when asked first and at
    50% afterwards (or at 80% each time when `still`), and a made-up timeline in which the element sounds from 5 s
    before this was made, and 10 changes follow, one every 0.5 s, the first at `first_at` s after this was made:
    Windows by `windows_step` dB, the gain by `gain_step` dB `lag` s later. `silent_after`: the element stops that many
    seconds after this was made."""

    def __init__(self, windows_step=-0.5, gain_step=+0.5, lag=0.03, first_at=0.5, silent_after=None, still=False):
        self.still = still
        base = e2e.clock()
        self.asked, self.link, self.levels, self.delays, self.waits = 0, linked(), [(base - 5, -15.0)], [], []
        windows, log = walk(10, 0.5, windows_step, gain_step, lag, windows=-3.0, gain=-12.0)
        shift = base + first_at - (T0 + 0.5)
        self.windows_log = [(base - 5, -3.0)] + [(t + shift, db) for t, db in windows]
        self.log = [[(base - 5) * 1000, 1, 10 ** (-12 / 20), False, True]] + [
            [round(ms + shift * 1000)] + rest for ms, *rest in log]
        if silent_after is not None:
            stop = round((base + silent_after) * 1000)
            self.log = sorted([line[:4] + [line[4] and line[0] < stop] for line in self.log] +
                              [[stop, 1, 10 ** (-12 / 20), False, False]])
        self.end = base + first_at + 6

    def windows(self):
        self.asked += 1
        return {"scalar": 0.8, "db": -3.0} if self.asked == 1 or self.still else {"scalar": 0.5, "db": -8.0}

    def heard(self):
        """One sample of the timeline now, as Ear.heard takes it."""
        now = e2e.clock()
        return self.segments(now - 0.001, now + 0.001)[-1][2]

    def level(self):
        self.levels.append((e2e.clock(), -15.0))
        return -15.0

    def wait(self, seconds):
        self.waits.append(seconds)

    def shortest(self):
        return 0.006

    def describe_clocks(self):
        return "made up"

    def segments(self, since, until=None):
        return e2e.heard_timeline(self.windows_log, self.log, self.link, since, self.end if until is None else until)


class FakeObserver:
    def __init__(self):
        self.sessions, self.lines, self.moves = self, [], []

    def events(self, since, until=None):
        return list(self.moves)

    def poll(self):
        return self.lines

    seen = e2e.WindowsLog.seen


def offline_case(ear, name="test_f1_windows_above_50_stays_where_it_is"):
    case = cases.VolumeRules(name)
    case.timeline, case.observer, case.ear = e2e.Timeline("offline"), FakeObserver(), ear
    case.sounding_at, case.ready_at, case.gestures, case.silences = e2e.clock() - 10, e2e.clock() - 5, [], []
    return case


class TheSteadyCheck(unittest.TestCase):
    """(f) since #442: Windows stays where the listener left it, and only the drain is heard."""

    def check(self, ear, case=None):
        (case or offline_case(ear)).assert_windows_stays_and_only_the_drain_is_heard(seconds=5)

    def test_nothing_moving_passes(self):
        self.check(FakeEar(windows_step=0.0, gain_step=0.0, still=True))

    def test_a_windows_move_fails(self):
        # The observer saw Windows change although nobody touched it: the player moved it.
        case = offline_case(FakeEar(windows_step=0.0, gain_step=0.0, still=True))
        case.observer.moves.append({"kind": "event", "t": e2e.clock(), "scalar": 0.79})
        with self.assertRaises(AssertionError) as caught:
            self.check(case.ear, case)
        self.assertIn(cases.F_RULE, str(caught.exception))
        # Windows read elsewhere at the end of the check, with no event seen: the same.
        with self.assertRaises(AssertionError) as caught:
            self.check(FakeEar(windows_step=0.0, gain_step=0.0))
        self.assertIn(cases.F_RULE, str(caught.exception))

    def test_a_return_step_the_gain_makes_up_still_fails(self):
        # The old return to 50%: Windows steps down and the gain makes up, so nothing is heard, yet Windows moved.
        with self.assertRaises(AssertionError) as caught:
            self.check(FakeEar())
        self.assertIn(cases.F_RULE, str(caught.exception))

    def test_a_quieter_gain_fails(self):
        with self.assertRaises(AssertionError) as caught:
            self.check(FakeEar(windows_step=0.0, gain_step=-0.5, still=True))
        self.assertIn("what was heard changed by more than the drain: ", str(caught.exception))
        self.assertIn("quieter for good", str(caught.exception))

    def test_a_louder_gain_fails(self):
        with self.assertRaises(AssertionError) as caught:
            self.check(FakeEar(windows_step=0.0, gain_step=+0.5, still=True))
        self.assertIn("louder", str(caught.exception))

    def test_a_failure_message_shows_windows_re_reads(self):
        case = offline_case(FakeEar(windows_step=0.0, gain_step=-0.5, still=True))
        case.observer.lines.append(line("read", e2e.clock(), -8.0, 0.59))
        with self.assertRaises(AssertionError) as caught:
            self.check(case.ear, case)
        self.assertIn("Windows' events and re-reads since the case began: [{'kind': 'read', ", str(caught.exception))

    def test_the_check_starts_after_a_period_of_sound(self):
        ear = FakeEar(windows_step=0.0, gain_step=0.0, still=True)
        case = offline_case(ear)
        case.sounding_at = e2e.clock() - 0.5
        self.check(ear, case)
        self.assertTrue(1.4 < ear.waits[0] <= 1.5, ear.waits)

    def test_a_check_in_which_nothing_is_heard_fails(self):
        with self.assertRaises(AssertionError) as caught:
            self.check(FakeEar(windows_step=0.0, gain_step=0.0, still=True, silent_after=0.5))
        self.assertIn("what was heard is known for only", str(caught.exception))


def offline_tear_down(ear, silences=(), gestures=(), case=None):
    """tearDown's check of the whole case, with the browser, the keys file and the Windows volume left alone."""
    case = case or offline_case(ear, "test_d1_a_hand_raise_at_full_gain_sets_the_level")
    case.ready_at, case.silences, case.gestures = ear.end - 7, list(silences), list(gestures)
    nothing = types.SimpleNamespace(release_all=lambda: None, close=lambda: None, stop=lambda: None)
    case.keyboard = case.page = case.edge = nothing
    with mock.patch.object(cases.live, "reset_keys_file", return_value=True), \
            mock.patch.object(cases.live, "set_volume"), mock.patch.object(case.timeline, "save") as save:
        case.tearDown()
    save.assert_not_called()            # setUp's cleanup saves the case once, after tearDown or a failed setUp
    return case


class TheWholeCaseCheck(unittest.TestCase):
    """tearDown's check of the whole case, with the browser, the keys file and the Windows volume left alone."""

    tear_down = staticmethod(offline_tear_down)

    def test_a_case_below_the_level_passes(self):
        case = self.tear_down(FakeEar())
        self.assertEqual(case.timeline.items[-1]["above"], [])
        self.assertEqual(case.timeline.items[-1]["known"], 1.0)

    def test_louder_than_the_level_fails(self):
        with self.assertRaises(AssertionError) as caught:
            self.tear_down(FakeEar(windows_step=+0.5, gain_step=0.0))     # Windows walks up past the level
        self.assertIn("rose above the listener's level", str(caught.exception))

    def test_a_case_in_which_nothing_is_heard_fails_unless_it_was_paused(self):
        ear = FakeEar(silent_after=0.5)
        with self.assertRaises(AssertionError) as caught:
            self.tear_down(ear)
        self.assertIn("is known for only", str(caught.exception))
        self.tear_down(FakeEar(silent_after=0.5), silences=[(ear.end - 6, ear.end + 1)])


class LateEar(FakeEar):
    """A FakeEar with one measured delay too late for the timeline, as Ear.shortest then refuses."""

    def shortest(self):
        raise AssertionError(e2e.late_error([0.013], 3))


class LateCallback(unittest.TestCase):
    """A delay too late for the timeline fails each check of what was heard with the case so far (why), after a note
    under the check's name, which cache/e2e.log and the job log's group of every case's checks show."""

    def assert_late(self, case, caught, check):
        self.assertIn("after 1 of 3 of the harness's own sets", str(caught.exception))
        self.assertIn("What the case saw:", str(caught.exception))
        self.assertEqual(case.timeline.items[-1]["what"], check)
        self.assertIn("after 1 of 3 of the harness's own sets", case.timeline.items[-1]["late"])

    def test_the_whole_case(self):
        case = offline_case(LateEar(), "test_d1_a_hand_raise_at_full_gain_sets_the_level")
        with self.assertRaises(AssertionError) as caught:
            offline_tear_down(case.ear, case=case)
        self.assert_late(case, caught, "whole case")

    def test_the_steady_check(self):
        case = offline_case(LateEar(still=True))
        with self.assertRaises(AssertionError) as caught:
            case.assert_windows_stays_and_only_the_drain_is_heard(seconds=5)
        self.assert_late(case, caught, "steady")

    def test_after_the_silence(self):
        case = offline_case(LateEar(), SILENCE_CASE)
        with self.assertRaises(AssertionError) as caught:
            run_silence_case(case)
        self.assert_late(case, caught, "after the silence")


class Watching:
    """A stand-in for e2e.hand_steps and the observer together: each set is seen `late(k)` s after it, and its line
    reaches the observer's file `arrives` s after that; the sets numbered in `unseen` make no event. `sleeps`: the
    hand waits for real; otherwise its sets are placed back in time, as if its waits had gone by."""

    def __init__(self, late=lambda k: 0.001, arrives=0.0, unseen=(), sleeps=False):
        self.lines, self.late, self.arrives, self.unseen, self.points = [], late, arrives, set(unseen), []
        self.sleeps = sleeps

    def hand_steps(self, points):
        self.points.append(list(points))
        at, sets = e2e.clock() - (0 if self.sleeps else sum(wait for _, wait in points)), []
        for k, (percent, wait) in enumerate(points):
            sets.append([percent, at, at + 0.0002])
            if k not in self.unseen:
                self.lines.append({"kind": "event", "t": at + self.late(k), "scalar": percent / 100,
                                   "arrives": at + self.late(k) + self.arrives})
            if self.sleeps:
                time.sleep(wait)
                at = e2e.clock()
            else:
                at += wait
        return sets

    def events(self, since, until=None):
        now = e2e.clock()
        return [line for line in self.lines if line["arrives"] <= now and line["t"] >= since
                and (until is None or line["t"] <= until)]


class Calibration(unittest.TestCase):
    """How late Windows calls the observer: measured by the class with sets of its own before the player starts,
    added to by the hand of every case, and refused when one call came too late for the timeline."""

    def test_the_class_measures_with_ten_sets_and_waits_for_their_last_events(self):
        watching = Watching(late=lambda k: 0.001 + k / 10000, arrives=0.2)
        with mock.patch.object(e2e, "hand_steps", side_effect=watching.hand_steps):
            delays = e2e.measure_callback(watching)
        self.assertEqual(watching.points, [[(52, 0.15), (50, 0.15)] * 5])
        self.assertEqual([round(d, 4) for d in delays], [round(0.001 + k / 10000, 4) for k in range(10)])

    def test_a_calibration_that_saw_too_few_sets_fails(self):
        watching = Watching(unseen=(1, 4, 7))
        with mock.patch.object(e2e, "hand_steps", side_effect=watching.hand_steps), \
                self.assertRaises(AssertionError) as caught:
            e2e.measure_callback(watching)
        self.assertIn("Windows reported 7 of the 10 sets", str(caught.exception))
        watching = Watching(unseen=(1, 4))
        with mock.patch.object(e2e, "hand_steps", side_effect=watching.hand_steps):
            self.assertEqual(len(e2e.measure_callback(watching)), 8)

    def test_one_call_too_late_for_the_timeline_fails_rather_than_widening_it(self):
        watching = Watching(late=lambda k: 0.013 if k == 3 else 0.001)
        with mock.patch.object(e2e, "hand_steps", side_effect=watching.hand_steps), \
                self.assertRaises(AssertionError) as caught:
            e2e.measure_callback(watching)
        self.assertIn("up to 13.0 ms after 1 of 10 of the harness's own sets", str(caught.exception))
        ear = e2e.Ear(None, None, e2e.Timeline("t"), level_from="page", delays=[0.001, 0.0124])
        self.assertAlmostEqual(ear.shortest(), 0.0248)
        ear.delays.append(0.013)                         # a case's own hand, held up once
        self.assertAlmostEqual(ear.callback_s(), e2e.CALLBACK_MOST_S)
        with self.assertRaises(AssertionError) as caught:
            ear.shortest()
        self.assertIn("after 1 of 3 of the harness's own sets", str(caught.exception))
        self.assertIn("(3 measured), 1 of them too late for the timeline; stretches shorter than 25.0 ms",
                      ear.describe_clocks())             # a failure message that shows it must not fail itself

    def test_a_hand_in_a_case_adds_the_delays_of_its_own_sets(self):
        watching, ended = Watching(late=lambda k: 0.002, sleeps=True), []

        def hand(points):                                # a hand that moves for 0.6 s, as the 1 s ramps do
            sets = watching.hand_steps(points)
            ended.append(e2e.clock())
            return sets

        case = offline_case(types.SimpleNamespace(delays=[0.001], wait=time.sleep))
        case.observer = watching
        with mock.patch.object(e2e, "hand_steps", side_effect=hand):
            begin = case.by_hand((52, 0.6), (50, 0))
        self.assertEqual([round(d, 4) for d in case.ear.delays], [0.001, 0.002, 0.002])
        self.assertEqual(len(case.gestures), 1)
        self.assertEqual(case.gestures[0][0], begin)
        # The listener's own raise is left out until SETTLE_S after the hand's last set, not after its first.
        self.assertAlmostEqual(case.gestures[0][1], ended[0] + cases.SETTLE_S, delta=0.05)

    def test_the_class_measures_before_the_player_starts_and_its_cases_start_from_it(self):
        order, observer = [], types.SimpleNamespace(stop=lambda: None)

        def measure(watched):
            order.append(("measure", watched))
            return [0.001] * 10

        def start_player():
            order.append(("player", None))
            return {"pid": 1}

        rules = cases.VolumeRules
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            for target, name, kwargs in (
                    (e2e, "require_websocket", {}), (e2e, "find_edge", {"return_value": "msedge.exe"}),
                    (cases.live, "stop_player", {}), (cases.live, "set_volume", {}),
                    (cases.live, "hotkeys_file", {"return_value": Path(folder) / "none.txt"}),
                    (e2e, "Observer", {"return_value": observer}), (e2e, "measure_callback", {"side_effect": measure}),
                    (e2e, "start_player", {"side_effect": start_player}),
                    (cases.live, "integrity", {"return_value": cases.live.ORDINARY}),
                    (e2e, "player_processes", {"return_value": [2]}), (cases.live, "Keyboard", {}),
                    (e2e, "Mouse", {}), (e2e, "Tracks", {}), (rules, "check_the_runner", {}), (time, "sleep", {})):
                stack.enter_context(mock.patch.object(target, name, **kwargs))
            try:
                rules.setUpClass()
                delays = rules.delays
            finally:
                rules.doClassCleanups()
                for name in ("observer", "delays", "keyboard", "mouse", "tracks"):
                    if name in vars(rules):
                        delattr(rules, name)
        self.assertEqual(order, [("measure", observer), ("player", None)])
        self.assertEqual(delays, [0.001] * 10)


class PressLog:
    """A keyboard and a mouse that note when each of their events went out (`up_takes`: how long a key-up call
    takes), and an ear that notes each read of the page and gives `heard` in turn."""

    def __init__(self, up_takes=0.0, heard=(-20.0,)):
        self.notes, self.up_takes, self.heard_values, self.delays = [], up_takes, list(heard), []

    def note(self, what):
        self.notes.append((what, e2e.clock()))

    def down(self, *keys):
        self.note("down")

    def up(self, *keys):
        time.sleep(self.up_takes)
        self.note("up")

    def release_all(self):
        pass

    def wheel(self, clicks):
        self.note("wheel")

    def over(self, title):
        return 1, 2

    def owner_at(self, x, y):
        return 7

    def wait(self, seconds):
        self.note("read")

    def heard(self):
        self.note("read")
        return self.heard_values.pop(0) if len(self.heard_values) > 1 else self.heard_values[0]

    def windows(self):
        return {"scalar": 0.5, "db": -8.0}

    def describe_clocks(self):
        return "made up"

    def at(self, what):
        return [t for name, t in self.notes if name == what]


class SlowPage:
    """A page whose reads take `seconds` in turn, then 5 ms each."""

    def __init__(self, *seconds):
        self.seconds = list(seconds)

    def state(self, since):
        time.sleep(self.seconds.pop(0) if self.seconds else 0.005)
        return {"now": time.time() * 1000, "audio": None, "log": [], "total": 0}

    def own_volume(self):
        return {"ceilingDb": -10.0}


class TimedPresses(unittest.TestCase):
    """The keys tell a tap from a long press by how long the key stays down (no tap from 0.5 s on, keys.py TAP_MAX_MS),
    so no read of the page goes inside a short timed key press, where one slow read would stretch it."""

    def test_a_short_hold_lasts_what_it_says_although_a_read_is_slow(self):
        keys = PressLog()
        case = offline_case(e2e.Ear(FakeObserver(), SlowPage(0.005, 0.3), e2e.Timeline("t"), level_from="page"))
        case.keyboard = keys
        down, up = case.hold("LCTRL", 0.4)
        self.assertLess(up - down, 0.45)
        self.assertLess(keys.at("up")[0] - keys.at("down")[0], 0.45)

    def run_body(self, name, keys):
        case = offline_case(keys, name)
        case.keyboard = case.mouse = keys
        window = types.SimpleNamespace(pid=7)
        with mock.patch.object(cases.live, "open_front_window", return_value=window), \
                mock.patch.object(cases.live, "stop"):
            try:
                method = getattr(cases.VolumeRules, name)
                getattr(method, "__wrapped__", method)(case)    # the body, without a live.known mark around it
            finally:
                case.doCleanups()

    def test_left_ctrl_with_the_wheel_reads_nothing_while_the_key_is_down(self):
        keys = PressLog()
        self.run_body("test_h1_left_ctrl_with_the_mouse_wheel_does_not_lower", keys)
        (down,), (up,), wheels = keys.at("down"), keys.at("up"), keys.at("wheel")
        self.assertEqual([t for t in keys.at("read") if down <= t <= up], [])
        self.assertLess(wheels[0] - down, 0.15)            # the first wheel well before the 0.5 s of a hold
        self.assertLess(up - down, 1.3)

    def test_a_slow_tap_stretched_to_a_hold_is_an_error_not_the_rule(self):
        name = "test_h2_a_slow_tap_of_left_ctrl_is_a_tap_and_does_not_lower"
        self.run_body(name, PressLog(heard=(-20.0, -18.0)))
        with self.assertRaises(AssertionError) as caught:
            self.run_body(name, PressLog(up_takes=0.15, heard=(-20.0, -18.0)))
        self.assertIn("instead of 0.4 s", str(caught.exception))
        self.assertNotIn(cases.H2_RULE, str(caught.exception))


SILENCE_CASE = "test_e_a_windows_raise_while_paused_does_not_come_back_louder"


def run_silence_case(case):
    """Case e's body on `case`, offline, without any live.known around it: the page pauses at the first pausetoggle
    and plays again at the second (#544: posted to /api/cmd, no longer a held skip key). Returns (when it was sent,
    when it was sent) of each command, the shape the held keys had."""
    playing, sent = iter([None] + [{"volume": 0.25}] * 50), []
    case.keyboard = PressLog()
    case.page = types.SimpleNamespace(playing=lambda: {"audio": next(playing)})

    def api(path, body=None, timeout=10):
        if path == "/api/cmd":
            now = e2e.clock()
            sent.append((now, now))
        return 200, {"ok": True}

    with mock.patch.object(e2e, "hand_steps", return_value=[]), mock.patch.object(time, "sleep"), \
            mock.patch.object(cases.live, "api", api):
        method = getattr(cases.VolumeRules, SILENCE_CASE)
        getattr(method, "__wrapped__", method)(case)    # the body, without a live.known mark around it
    return sent


class Silence(unittest.TestCase):
    def test_the_pause_of_the_silence_case_is_left_out_of_what_must_be_heard(self):
        case = offline_case(FakeEar(), SILENCE_CASE)
        (pausing_down, _), (_, resuming_up) = run_silence_case(case)
        self.assertEqual(len(case.silences), 1)
        began, ended = case.silences[0]
        self.assertLessEqual(began, pausing_down)       # from just before the pause was sent
        self.assertLess(pausing_down - began, 0.5)
        self.assertGreaterEqual(ended, resuming_up)     # until the music played again, after the resume
        self.assertLessEqual(ended, e2e.clock())


class OwnerLead(unittest.TestCase):
    """A case starts only once the volume owner (#285) leads its page audibly, not as soon as it has a level: the
    owner keeps the level it had while it followed, after the last case's page closed, so a tap right after 'ready'
    could come before the owner leads the new page (a878a2e, case a1's first attempt). And only once the owner has a
    level after that: a page with no stored level has none at the lead entry until the first look (R8) a tick later
    (the review of #283: a fresh case whose lead came late found no level at its first self.level())."""

    def test_the_owner_leads_only_its_own_audible_page(self):
        leading = {"volume": "owner", "lead": True, "leadPid": 7, "audible": True, "levelDb": -10.5}
        self.assertTrue(e2e.owner_leads(leading, 7))
        self.assertTrue(e2e.owner_leads({"state": leading}, 7))
        for name, body in {"following": dict(leading, lead=False), "another page": dict(leading, leadPid=6),
                           "no page": dict(leading, leadPid=None), "not audible": dict(leading, audible=False),
                           "no answer": None, "not an object": [leading], "empty": {}}.items():
            with self.subTest(name):
                self.assertFalse(e2e.owner_leads(body, 7))

    def test_the_ear_asks_the_owner_and_notes_its_answer(self):
        timeline = e2e.Timeline("t")
        ear = e2e.Ear(None, FakePage(0.5), timeline, level_from="owner")
        answers = [(200, {"lead": False, "leadPid": None, "audible": False, "levelDb": -10.5}),
                   (200, {"lead": True, "leadPid": 7, "audible": True, "levelDb": -10.5})]
        with mock.patch.object(live, "api", side_effect=answers) as api:
            self.assertEqual((ear.leads(7), ear.leads(7)), (False, True))
        self.assertEqual([c.args[0] for c in api.call_args_list], ["/api/volume/state?token="] * 2)
        notes = [item for item in timeline.items if item["what"] == "lead"]
        self.assertEqual([(n["lead"], n["leadPid"], n["leads"]) for n in notes], [(False, None, False), (True, 7, True)])

    def test_the_pages_own_flow_always_leads_its_page(self):
        ear = e2e.Ear(None, FakePage(0.5), e2e.Timeline("t"), level_from="page")
        with mock.patch.object(live, "api", side_effect=AssertionError("asked the worker")):
            self.assertTrue(ear.leads(7))

    def test_set_up_waits_for_the_level_after_the_lead(self):
        source = inspect.getsource(cases.VolumeRules.setUp)
        level, lead = source.find("self.ear.level() is not None"), source.find("self.ear.leads(pid)")
        self.assertGreater(lead, 0, "setUp must wait until the owner leads this page before the case begins")
        self.assertGreater(level, lead, "setUp must wait for the level the owner has once it leads this page: the "
                           "level it kept from the last case's page passes at once, and a fresh page has none until "
                           "the first look")


def old_keys(keys=None):
    """Whether desktop/windows/hotkeys/keys.py (or the module `keys`) is still the keys from before #286: they press
    Windows' Volume keys for the flyout after a tap (keybd_event) and start a hold at 300 ms. Cases b, c, h1 and h2
    fail only with them. The end of a tap is the module's own TAP_MAX_MS (LOWER_AFTER_MS, the hold's start, before
    #443), imported as tests/desktop/test_keys.py imports it, so a harmless rewrite of keys.py's constants keeps the answer (the review of #283: a regex on the source
    took the first number after the first '=' on that line, and a reordered or parenthesised tuple, a named constant
    or 1_000 read as the old keys)."""
    if keys is None:
        from desktop.windows.hotkeys import keys
    tap_max = getattr(keys, "TAP_MAX_MS", getattr(keys, "LOWER_AFTER_MS", None))
    return ("keybd_event" in Path(keys.__file__).read_text(encoding="utf-8")
            or not isinstance(tap_max, int) or tap_max < 500)


class OldKeys(unittest.TestCase):
    """old_keys() reads the hold's start as Python does, so only the keys from before #286 count as old (the review
    of #283)."""

    def keys(self, text):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "keys.py"
        path.write_text(text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("stand_in_keys", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_harmless_rewrite_of_the_constants_keeps_the_keys_new(self):
        for name, text in {
                "as #443 writes it": "TAP_MAX_MS = 500\n",
                "as #286 writes them": "LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = 500, 75, 2\n",
                "reordered": "LOWER_EVERY_MS, LOWER_AFTER_MS, LOWER_STEP = 75, 500, 2\n",
                "parenthesised": "LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = (500, 75, 2)\n",
                "a named constant": "HOLD_MS = 500\nLOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = HOLD_MS, 75, 2\n",
                "an underscore": "LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = 1_000, 75, 2\n",
                "annotated": "LOWER_AFTER_MS: int = 500\n"}.items():
            with self.subTest(name):
                self.assertFalse(old_keys(self.keys(text)))

    def test_the_keys_from_before_286_are_old(self):
        for name, text in {
                "a hold from 300 ms": "LOWER_AFTER_MS, LOWER_EVERY_MS, LOWER_STEP = 300, 75, 2\n",
                "the flyout's presses": "LOWER_AFTER_MS = 500\n\n\ndef flyout(user32):\n"
                                        "    user32.keybd_event(0xAF, 0, 0, 0)\n",
                "no hold start": "LOWER_EVERY_MS, LOWER_STEP = 75, 2\n",
                "a tap of 300 ms at most": "TAP_MAX_MS = 300\n"}.items():
            with self.subTest(name):
                self.assertTrue(old_keys(self.keys(text)))


def no_volume_owner():
    """Whether the worker has no volume owner yet (volume/owner.py, #285). Cases a2, d2 and e fail only without it."""
    return not (ROOT / "volume" / "owner.py").exists()


class KnownMarks(unittest.TestCase):
    """No case is marked as known: since #285 the volume owner keeps the rules that the page's flow broke (a2, d2, e),
    and since #286 the volume key only sends commands and a hold starts at 500 ms, which fixes what the old keys broke
    (b, c, h1, h2). Each rule's words stay in its case's own assertion, so a mark that comes back can name them."""

    CASES = {"a2": "A2_RULE", "b": "B_RULE", "c": "C_RULE", "d2": "D2_RULE", "e": "E_RULE", "f1": "F_RULE",
             "g": "G_RULE", "h1": "H1_RULE", "h2": "H2_RULE"}

    def test_no_case_carries_a_mark(self):
        # The tree has what every mark waited for: the volume owner (#285) and the keys that only send commands (#286).
        self.assertEqual((no_volume_owner(), old_keys()), (False, False),
                         "(no_volume_owner(), old_keys()): the tree must have volume/owner.py (#285), and keys.py "
                         "without keybd_event and with TAP_MAX_MS of 500 or more (#286, #443), or a case would need its "
                         "live.known mark back")
        cases_ = {name: method for name, method in vars(cases.VolumeRules).items() if name.startswith("test_")}
        self.assertTrue(cases_)
        for name, method in cases_.items():
            with self.subTest(case=name):
                self.assertIsNone(getattr(method, "known", None))
                self.assertFalse(hasattr(method, "__wrapped__"))
                self.assertFalse(getattr(method, "__unittest_expecting_failure__", False))

    def test_every_rule_is_asserted_by_its_own_case(self):
        rules = {name for name in vars(cases) if name.endswith("_RULE")}
        self.assertEqual(rules, set(self.CASES.values()))
        for short, rule in self.CASES.items():
            with self.subTest(case=short):
                (name,) = [n for n in vars(cases.VolumeRules) if n.startswith(f"test_{short}_")]
                method = getattr(cases.VolumeRules, name)
                self.assertIn(rule, inspect.getsource(method).split("def ", 1)[1])
                self.assertTrue(hasattr(method, "start"))     # the case's starting state

    def test_no_case_uses_unittests_own_mark(self):
        source = (ROOT / "tests" / "exe" / "test_volume_e2e_live.py").read_text(encoding="utf-8")
        self.assertNotIn("unittest.expectedFailure", source)


class PageSwap(unittest.TestCase):
    """e2e.swap_page: the page's code changes as an update from main changes it, and the live host's own script, a
    change to which reloads the page, stays as it was."""

    HTML = ('<!doctype html><script id="live-host">\n/* host */ setTimeout(check, 1000);\n</script>\n<body>\n'
            '<script src="/ui/x.js"></script>\n<script>\nconst APP_NAME = 1;\nstartVolume();\n</script>\n'
            '</body>\n</html>\n')

    def test_the_comment_goes_at_the_end_of_the_last_script_only(self):
        swapped = e2e.swap_text(self.HTML, 7)
        self.assertEqual(swapped, self.HTML.replace("startVolume();\n</script>",
                                                    "startVolume();\n\n// e2e swap 7\n</script>"))
        self.assertNotEqual(e2e.swap_text(self.HTML, 8), swapped)     # every swap is a new version

    def test_a_page_without_its_own_script_after_the_host_is_refused(self):
        with self.assertRaises(AssertionError):
            e2e.swap_text("<html><body>no script</body></html>", 1)
        only_host = '<script id="live-host">\n/* host */\n</script>\n<body></body>'
        with self.assertRaises(AssertionError) as caught:
            e2e.swap_text(only_host, 1)
        self.assertIn("live host", str(caught.exception))

    def test_the_real_page_keeps_its_live_host(self):
        html = (ROOT / "player.html").read_text(encoding="utf-8")
        swapped = e2e.swap_text(html, 1)
        host = re.compile(r'<script id="live-host">.*?</script>', re.S)
        self.assertEqual(host.search(swapped).group(0), host.search(html).group(0))
        self.assertTrue(swapped.rstrip().endswith("// e2e swap 1\n</script>\n</body>\n</html>"))

    def swap(self, generations, error=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "player.html"
            path.write_bytes(self.HTML.encode("utf-8"))
            answers = iter(generations)
            page = types.SimpleNamespace(evaluate=lambda expression: error if "lastError" in expression
                                         else next(answers))
            timeline = e2e.Timeline("swap")
            with mock.patch.object(e2e, "PAGE_FILE", path), mock.patch.object(time, "sleep"):
                try:
                    before = e2e.swap_page(page, timeline, timeout=0.5)
                except AssertionError as failed:
                    return None, path.read_bytes(), str(failed), timeline
            return before, path.read_bytes(), None, timeline

    def test_the_swap_waits_for_a_new_generation_and_returns_the_old_file(self):
        before, now, failed, timeline = self.swap([1, 1, 1, 2, 2])
        self.assertIsNone(failed)
        self.assertEqual(before, self.HTML.encode("utf-8"))
        self.assertIn(b"// e2e swap ", now)
        self.assertEqual([item["what"] for item in timeline.items[-2:]], ["swap", "swapped"])

    def test_a_page_that_never_swaps_fails_and_the_file_is_put_back(self):
        before, now, failed, _ = self.swap(itertools.chain([1], itertools.repeat(1)), error="SyntaxError")
        self.assertIsNone(before)
        self.assertEqual(now, self.HTML.encode("utf-8"))
        self.assertIn("did not run the changed player.html", failed)
        self.assertIn("SyntaxError", failed)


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


def observer_stand_ins(endpoint=None):
    """A stand-in pycaw, comtypes and psutil for volume_observer: one endpoint that reports one event as the observer
    registers and is at 62% from its third reading on (a reading calls each getter twice), one active msedge.exe
    session, and a parent that is gone. `endpoint` replaces that endpoint."""
    guid = (ctypes.c_ubyte * 16)()

    class Endpoint:
        reads = 0

        def RegisterControlChangeNotify(self, callback):
            callback.on_notify(0.6, False, ctypes.pointer(guid), 2, None)

        def state(self):
            return (-7.746, 0.6) if self.reads < 4 else (-7.249, 0.62)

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

    device = types.SimpleNamespace(id="{stand-in}", FriendlyName="Speakers (stand-in)",
                                   EndpointVolume=endpoint or Endpoint())
    session = types.SimpleNamespace(ProcessId=42, Process=types.SimpleNamespace(name=lambda: "msedge.exe"), State=1)
    utilities = types.SimpleNamespace(GetSpeakers=lambda: device, GetAllSessions=lambda: [session])
    return {"comtypes": types.SimpleNamespace(CoInitializeEx=lambda flags: None, COINIT_MULTITHREADED=0),
            "psutil": types.SimpleNamespace(pid_exists=lambda pid: False),
            "pycaw": types.ModuleType("pycaw"),
            "pycaw.callbacks": types.SimpleNamespace(AudioEndpointVolumeCallback=object),
            "pycaw.pycaw": types.SimpleNamespace(AudioUtilities=utilities)}


class ObserverLines(unittest.TestCase):
    """volume_observer.main() and sessions() against a stand-in pycaw, comtypes and psutil: the lines carry what the
    harness reads (WindowsLog, Ear, why() and the runner check), and every time is the observer's clock()."""

    def setUp(self):
        had_flags = hasattr(sys, "coinit_flags")
        self.addCleanup(lambda: None if had_flags or not hasattr(sys, "coinit_flags") else delattr(sys, "coinit_flags"))

    def test_the_lines_carry_the_keys_the_harness_reads(self):
        ticks = iter(range(1, 100_000))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(sys.modules, observer_stand_ins()), \
                mock.patch.object(volume_observer, "apartment", return_value="MTA"), \
                mock.patch.object(volume_observer, "clock", side_effect=lambda: 5000.0 + next(ticks) / 1000), \
                mock.patch.object(volume_observer, "SESSIONS_EVERY_S", 3600):
            out, sessions = Path(folder) / "e2e-windows.log", Path(folder) / "e2e-sessions.log"
            self.assertEqual(volume_observer.main(str(out), 999999), 0)
            self.assertEqual(volume_observer.sessions(str(sessions), 999999), 0)
            log, listed = e2e.WindowsLog(out), e2e.WindowsLog(sessions)
            log.offset = listed.offset = 0
            lines, session_lines = log.poll(), listed.poll()
        kinds = {line["kind"]: line for line in reversed(lines)}
        self.assertEqual(set(kinds), {"start", "event", "read"})      # the sessions are a process of their own
        self.assertEqual([line["kind"] for line in session_lines], ["sessions"])
        # Every time is the observer's clock(), the one the harness reads too: the event's at the moment Windows
        # called, and the stand-in calls during the registration, before the start line.
        self.assertTrue(all(5000.0 < line["t"] < 5100.0 for line in lines + session_lines))
        self.assertLess(kinds["event"]["t"], kinds["start"]["t"])
        self.assertLessEqual({"db", "scalar", "muted", "range", "steps", "apartment", "name", "device"},
                             set(kinds["start"]))
        self.assertEqual((kinds["start"]["range"], kinds["start"]["apartment"]), ([-96.0, 0.0, 0.5], "MTA"))
        self.assertEqual(set(kinds["event"]), {"kind", "t", "scalar", "muted", "db", "null_context", "context"})
        self.assertEqual((kinds["event"]["db"], kinds["event"]["null_context"]), (-7.746, True))
        self.assertEqual((kinds["read"]["db"], kinds["read"]["scalar"]), (-7.249, 0.62))
        self.assertEqual(log.latest()["scalar"], 0.62)
        self.assertIsNotNone(listed.session("msedge.exe", 5000.0))

    def test_a_set_inside_a_re_read_never_puts_windows_back_a_step(self):
        # The f1 failure on the runner (#285) fits this to the millisecond: the owner's step from -5.5 to -6.0 dB lands
        # between the re-read's dB call and its scalar call, the observer writes that torn pair (-5.5 dB, the scalar
        # of -6.0) as a "read" line stamped after Windows' event for the step, db_changes sorts it after the event,
        # and the harness's timeline (the one heard_timeline reads) keeps Windows at -5.5 until the next step: the
        # page's make-up gain reads 0.46 dB louder for 1999 ms, which was never played. Windows calls the observer
        # during the set, as on the runner.
        scalars = {-5.5: 0.695848, -6.0: 0.673272}
        context = (ctypes.c_ubyte * 16)(*range(1, 17))          # the owner's own event context

        class Endpoint:
            db, armed, callback = -5.5, False, None

            def RegisterControlChangeNotify(self, callback):
                self.callback = callback

            def GetMasterVolumeLevel(self):
                db = self.db
                if self.armed:                                  # the owner's step lands right after this call
                    self.armed, self.db = False, -6.0
                    self.callback.on_notify(scalars[-6.0], False, ctypes.pointer(context), 2, None)
                return db

            def GetMasterVolumeLevelScalar(self):
                return scalars[self.db]

            def GetMute(self):
                return 0

            def GetVolumeRange(self):
                return (-96.0, 0.0, 0.5)

            def GetVolumeStepInfo(self):
                return (30, 51)

            def QueryHardwareSupport(self):                     # the last call of the start: the next read is a re-read
                self.armed = True
                return 7

        ticks = iter(range(1, 100_000))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(sys.modules, observer_stand_ins(Endpoint())), \
                mock.patch.object(volume_observer, "apartment", return_value="MTA"), \
                mock.patch.object(volume_observer, "clock", side_effect=lambda: 5000.0 + next(ticks) / 1000):
            out = Path(folder) / "e2e-windows.log"
            self.assertEqual(volume_observer.main(str(out), 999999), 0)
            log = e2e.WindowsLog(out)
            log.offset = 0
            lines = log.poll()
        event = next(line for line in lines if line["kind"] == "event")
        self.assertEqual((event["db"], event["null_context"]), (-6.0, False), lines)
        # Every reading is one moment of Windows: a dB with its own scalar, never the old dB with the new scalar.
        self.assertEqual([(line["kind"], line["db"]) for line in log.readings() if scalars[line["db"]] != line["scalar"]],
                         [], lines)
        # From Windows' event on, the timeline stays at -6.0.
        self.assertEqual({db for t, db in log.db_changes() if t >= event["t"]}, {-6.0}, lines)
        self.assertEqual(log.db_changes()[-1][1], -6.0)

    def test_a_re_read_is_stamped_where_windows_held_it(self):
        # A re-read sees -5.5, which no event announced, and the owner's step to -6.0 lands right after its last
        # call. Its "read" line must carry a time at which Windows was at -5.5, before Windows' event for -6.0; a time
        # taken after the reading sorted the old -5.5 after the event, as the torn read did.
        scalars = {-5.0: 0.719178, -5.5: 0.695848, -6.0: 0.673272}
        context = (ctypes.c_ubyte * 16)(*range(1, 17))

        class Endpoint:
            db, mutes, callback = -5.0, 0, None

            def RegisterControlChangeNotify(self, callback):
                self.callback = callback

            def GetMasterVolumeLevel(self):
                return self.db

            def GetMasterVolumeLevelScalar(self):
                return scalars[self.db]

            def GetMute(self):
                self.mutes += 1
                if self.mutes == 2:                             # after the start's reading: -5.5 with no event
                    self.db = -5.5
                elif self.mutes == 4:                           # after the first re-read's last call: the owner's step
                    self.db = -6.0
                    self.callback.on_notify(scalars[-6.0], False, ctypes.pointer(context), 2, None)
                return 0

            def GetVolumeRange(self):
                return (-96.0, 0.0, 0.5)

            def GetVolumeStepInfo(self):
                return (30, 51)

            def QueryHardwareSupport(self):
                return 7

        ticks = iter(range(1, 100_000))
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(sys.modules, observer_stand_ins(Endpoint())), \
                mock.patch.object(volume_observer, "apartment", return_value="MTA"), \
                mock.patch.object(volume_observer, "clock", side_effect=lambda: 5000.0 + next(ticks) / 1000):
            out = Path(folder) / "e2e-windows.log"
            self.assertEqual(volume_observer.main(str(out), 999999), 0)
            log = e2e.WindowsLog(out)
            log.offset = 0
            lines = log.poll()
        self.assertEqual([(line["kind"], line["db"]) for line in lines],
                         [("start", -5.0), ("read", -5.5), ("event", -6.0)], lines)
        self.assertLess(lines[1]["t"], lines[2]["t"], lines)
        self.assertEqual([db for _, db in log.db_changes()], [-5.0, -5.5, -6.0])

    def test_a_reading_that_never_holds_writes_no_read_line(self):
        # A volume that moves during every one of READ_TRIES readings (a hand dragging the slider) gives no "read"
        # line rather than a torn one, and its event no dB; the event itself is still written.
        guid = (ctypes.c_ubyte * 16)()

        class Endpoint:
            calls, callback = 0, None

            def RegisterControlChangeNotify(self, callback):
                callback.on_notify(0.5, False, ctypes.pointer(guid), 2, None)

            def GetMasterVolumeLevel(self):
                self.calls += 1
                return -10.0 if self.calls <= 2 else -10.0 - self.calls / 100    # holds for the start only

            def GetMasterVolumeLevelScalar(self):
                return 0.5

            def GetMute(self):
                return 0

            def GetVolumeRange(self):
                return (-96.0, 0.0, 0.5)

            def GetVolumeStepInfo(self):
                return (30, 51)

            def QueryHardwareSupport(self):
                return 7

        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(sys.modules, observer_stand_ins(Endpoint())), \
                mock.patch.object(volume_observer, "apartment", return_value="MTA"):
            out = Path(folder) / "e2e-windows.log"
            self.assertEqual(volume_observer.main(str(out), 999999), 0)
            log = e2e.WindowsLog(out)
            log.offset = 0
            lines = log.poll()
        self.assertEqual([(line["kind"], line["db"]) for line in lines], [("start", -10.0), ("event", None)])

    def test_the_command_line_runs_the_events_or_the_sessions(self):
        # The script as e2e.Observer starts it, its last argument naming the mode; with none, the events.
        ole32 = types.SimpleNamespace(CoGetApartmentType=lambda kind, qualifier: 0)
        for mode, wanted in ((None, {"start", "event", "read"}), ("sessions", {"sessions"})):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(sys.modules, observer_stand_ins()), \
                    mock.patch.object(ctypes, "oledll", types.SimpleNamespace(ole32=ole32), create=True):
                out = Path(folder) / "out.log"
                argv = ["volume_observer.py", str(out), "999999"] + ([mode] if mode else [])
                with mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as ended:
                    runpy.run_path(volume_observer.__file__, run_name="__main__")
                log = e2e.WindowsLog(out)
                log.offset = 0
                kinds = [line["kind"] for line in log.poll()]
            self.assertEqual(ended.exception.code, 0, kinds)
            self.assertEqual(set(kinds), wanted)

    def test_the_observer_runs_one_process_for_the_events_and_one_for_the_sessions(self):
        started = []

        def popen(args, **kwargs):
            started.append(args[-3:])
            if args[-1] == "events":                      # the events' process says it started
                with open(args[-3], "a", encoding="utf-8") as f:
                    f.write(json.dumps(line("start", time.time(), -10.0)) + "\n")
            return types.SimpleNamespace()

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(e2e.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(e2e.live, "stop") as stopped:
            events, listing = Path(folder) / "e2e-windows.log", Path(folder) / "e2e-sessions.log"
            observer = e2e.Observer(events, listing, timeout=5)
            observer.stop()
        self.assertEqual(started, [[str(events), str(os.getpid()), "events"], [str(listing), str(os.getpid()), "sessions"]])
        self.assertEqual((observer.path, observer.sessions.path), (events, listing))
        self.assertEqual(stopped.call_count, 2)


class TheHand(unittest.TestCase):
    def test_the_hands_script_reports_each_set_on_the_observers_clock(self):
        # e2e.hand_steps runs its script on the exe's Python (live.bundled); here it runs on this Python, with a
        # stand-in pycaw, in the same way: the prelude of live.bundled, a fresh process, the last line as JSON.
        scripts = []
        with mock.patch.object(e2e.live, "bundled", side_effect=lambda code, timeout=30: scripts.append(code)):
            e2e.hand_steps([(52, 0.01), (50, 0)])
        stand_in = ("class EndpointVolume:\n"
                    "    def SetMasterVolumeLevelScalar(self, scalar, context):\n"
                    "        assert context is None\n"
                    "class Speakers:\n"
                    "    EndpointVolume = EndpointVolume()\n"
                    "class AudioUtilities:\n"
                    "    GetSpeakers = staticmethod(lambda: Speakers())\n")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "pycaw").mkdir()
            (Path(folder) / "pycaw" / "__init__.py").write_text("")
            (Path(folder) / "pycaw" / "pycaw.py").write_text(stand_in)
            prelude = "import json, sys; sys.path.insert(0, %r)\n" % folder
            done = subprocess.run([sys.executable, "-X", "utf8", "-B", "-c", prelude + scripts[0]], cwd=folder,
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        sets = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual([percent for percent, _, _ in sets], [52.0, 50.0])
        now = volume_observer.clock()
        self.assertTrue(all(now - 60 < before <= after <= now for _, before, after in sets))
        self.assertGreaterEqual(sets[1][1] - sets[0][1], 0.01)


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

    def test_the_job_log_shows_every_cases_checks_of_what_was_heard(self):
        # The artifact is not always reachable, and the tail of e2e.log keeps only the last cases. Every case's page
        # line says how its page opened and which side held a slow one; a cloud session reads only the job log.
        workflow = (ROOT / ".github" / "workflows" / "exe-live.yml").read_text(encoding="utf-8")
        pattern = re.search(r"Select-String -Path exe-report/e2e\.log -Pattern '([^']+)' -Raw", workflow).group(1)
        timeline = e2e.Timeline("tests.exe.test_volume_e2e_live.VolumeRules.test_f1")
        timeline.note("start")
        timeline.note("page", served_ms=12, navigated_ms=11500, held_by="worker", failed="the browser opened ...")
        for what in ("ready", "steady", "level", "whole case"):
            timeline.note(what)
        with tempfile.TemporaryDirectory() as folder:
            timeline.save(Path(folder) / "e2e.log")
            lines = (Path(folder) / "e2e.log").read_text(encoding="utf-8").splitlines()
        shown = [json.loads(text).get("what", "case") for text in lines if re.search(pattern, text)]
        self.assertEqual(shown, ["case", "page", "steady", "whole case"])


class FakeConnection:
    """A DevTools WebSocket: records what is sent and gives what the test puts in its inbox (None closes it)."""

    def __init__(self):
        self.sent, self.inbox = [], queue.Queue()

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self):
        item = self.inbox.get()
        if item is None:
            raise ConnectionError("closed")
        return item

    def close(self):
        self.inbox.put(None)


class DevTools(unittest.TestCase):
    def test_a_call_is_waited_for_again_until_its_answer_comes(self):
        connection = FakeConnection()
        cdp = e2e.Cdp(None, connection=connection)
        self.addCleanup(cdp.close)
        pending = cdp.start("Page.navigate", {"url": "http://127.0.0.1:8791/"})
        with self.assertRaises(TimeoutError):
            cdp.finish(pending, 0.05)
        connection.inbox.put(json.dumps({"id": connection.sent[0]["id"], "result": {"frameId": "F"}}))
        self.assertEqual(cdp.finish(pending, 2), {"frameId": "F"})
        self.assertEqual(connection.sent[0]["method"], "Page.navigate")
        connection.inbox.put(json.dumps({"id": 2, "result": {"ok": 1}}))
        self.assertEqual(cdp.call("Page.enable", timeout=2), {"ok": 1})

    def test_a_connection_that_closes_ends_the_wait(self):
        connection = FakeConnection()
        cdp = e2e.Cdp(None, connection=connection)
        pending = cdp.start("Page.navigate")
        connection.close()
        with self.assertRaises(ConnectionError):
            cdp.finish(pending, 2)
        self.assertIsNone(cdp.arrived(pending), "no answer came")

    def test_the_time_an_answer_came_is_kept_for_a_caller_busy_elsewhere(self):
        connection = FakeConnection()
        cdp = e2e.Cdp(None, connection=connection)
        self.addCleanup(cdp.close)
        pending = cdp.start("Page.navigate")
        self.assertIsNone(cdp.arrived(pending))
        connection.inbox.put(json.dumps({"id": connection.sent[0]["id"], "result": {}}))
        came = time.monotonic()
        time.sleep(0.4)                                 # the caller is asking the worker for the page meanwhile
        cdp.finish(pending, 2)
        self.assertLess(cdp.arrived(pending) - came, 0.2)


def answer(took=0.01, why=None, failed=0, first=None, first_at=None, wrong=False):
    """What e2e.page_served gives: the page after `took` s (why None), or what went wrong."""
    return e2e.Served(took, why, failed, first, first_at, wrong)


REFUSED = "URLError: <urlopen error [Errno 111] Connection refused>"
TIMED_OUT = "URLError: <urlopen error timed out>"


class PageHandler(BaseHTTPRequestHandler):
    """A worker that serves the page at "/", JSON at "/json", nothing at "/missing", the page 1 s late at "/slow",
    HTTP 500 to the first two requests for "/500-then-page" and the page afterwards, and at "/closed-then-page" closes
    the first connection without an answer and serves the page afterwards. `server.hits` counts the requests."""

    def do_GET(self):
        hits = self.server.hits[self.path] = self.server.hits.get(self.path, 0) + 1
        if self.path == "/slow":
            time.sleep(1.0)
        if self.path == "/closed-then-page" and hits == 1:
            self.close_connection = True
            return
        status, kind = {"/json": (200, "application/json"), "/missing": (404, "application/json")}.get(
            self.path, (200, "text/html"))
        if self.path == "/500-then-page" and hits <= 2:
            status, kind = 500, "text/html"
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>player</title>" if kind == "text/html" else b"{}")

    def log_message(self, *args):
        pass


class QuietServer(ThreadingHTTPServer):
    hits = None

    def handle_error(self, request, client_address):
        pass                                            # "/slow" writes after the test gave up on it


class NavigatingCdp:
    """The DevTools calls of a tab whose Page.navigate answers `result` after `after` s, or never (None). Records the
    order of what happens in `events`, shared with the stand-in for page_served."""

    def __init__(self, events, after=0.0, result=None):
        self.events, self.after, self.result, self.began = events, after, result or {"frameId": "F"}, None
        self.handlers, self.errors = {}, []

    def on(self, method, handler):
        self.handlers[method] = handler

    def call(self, method, params=None, timeout=10):
        self.events.append(method)
        return {}

    def start(self, method, params=None):
        self.events.append(method)
        self.began = time.monotonic()
        return method

    def due(self):
        return None if self.after is None else self.began + self.after

    def finish(self, pending, timeout):
        now, due = time.monotonic(), self.due()
        if due is None or due > now + timeout:
            time.sleep(timeout)
            raise TimeoutError(f"DevTools {pending}: no answer within {timeout} s")
        time.sleep(max(0.0, due - now))
        return self.result

    def arrived(self, pending):
        due = self.due()
        return due if due is not None and time.monotonic() >= due else None


class FailingCdp(NavigatingCdp):
    """The DevTools calls of a tab whose Page.navigate never answers, until `fails_after` s in DevTools raises `error`:
    a ConnectionError when the connection closes (no answer came), a RuntimeError when DevTools answered the call with
    an error (its answer came then)."""

    def __init__(self, events, fails_after, error):
        super().__init__(events, after=None)
        self.fails_after, self.error, self.failed_at = fails_after, error, None

    def finish(self, pending, timeout):
        if time.monotonic() - self.began >= self.fails_after:
            self.failed_at = self.failed_at or time.monotonic()
            raise self.error
        return super().finish(pending, timeout)

    def arrived(self, pending):
        return self.failed_at if isinstance(self.error, RuntimeError) else None


class OpeningThePage(unittest.TestCase):
    """Page.navigate answers only once the browser has the page's response, so a late answer alone cannot say whether
    the worker or the browser held it (#283: one ran past the 10 s of a DevTools call on the runner). The worker
    serving the page to the test first and the navigation may each take PAGE_SLOW_S; slower, the case fails and names
    the side. The worker must also serve the test at the first try. Every opening leaves a "page" note in the case's
    timeline."""

    URL = "http://127.0.0.1:8791/"

    def page(self, cdp):
        page = e2e.Page.__new__(e2e.Page)
        page.cdp, page.base, page.target, page.timeline = cdp, "http://127.0.0.1:9", "T", e2e.Timeline("offline")
        page.tab = lambda: {"url": "about:blank", "title": "about:blank"}
        return page

    def served(self, events, *answers, delay=0.0):
        """A stand-in for e2e.page_served that gives `answers` in turn (the last one again), each after `delay` s
        but the first, and records each call."""
        answers = list(answers)

        def served(url, timeout):
            if any(e[0] == "served" for e in events if isinstance(e, tuple)):
                time.sleep(delay)
            events.append(("served", url, timeout))
            return answers.pop(0) if len(answers) > 1 else answers[0]
        return mock.patch.object(e2e, "page_served", side_effect=served)

    def looks_every(self, seconds=0.05):
        return mock.patch.object(e2e, "NAVIGATION_LOOK_S", seconds)

    def note(self, page):
        notes = [item for item in page.timeline.items if item["what"] == "page"]
        self.assertEqual(len(notes), 1, page.timeline.items)
        return notes[0]

    def local_worker(self):
        """The base address of a real local server with PageHandler's paths, and its hits."""
        server = QuietServer(("127.0.0.1", 0), PageHandler)
        server.hits = {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}", server.hits

    def test_a_new_page_has_the_worker_serve_the_page_then_navigates_with_the_page_load_deadline(self):
        events = []
        cdp = NavigatingCdp(events)
        listed = [{"type": "page", "id": "T", "url": "about:blank", "webSocketDebuggerUrl": "ws://tab"}]
        def browser(url, timeout=2):
            return {"Browser": "Edge"} if url.endswith("/version") else listed
        timeline = e2e.Timeline("offline")
        with mock.patch.object(e2e, "http_json", side_effect=browser), \
                mock.patch.object(e2e, "Cdp", return_value=cdp), self.served(events, answer(0.012)):
            page = e2e.Page(9222, e2e.Tracks(), {"gainDb": -12, "ceilingDb": -10.5}, timeline=timeline)
        self.assertEqual([e if isinstance(e, str) else e[0] for e in events],
                         ["Page.enable", "Page.addScriptToEvaluateOnNewDocument", "Fetch.enable", "served",
                          "Page.navigate"])
        self.assertEqual(events[3][1:], (self.URL.rstrip("/") + "/", e2e.PAGE_LOAD_S))
        self.assertGreater(e2e.PAGE_LOAD_S, e2e.PAGE_SLOW_S, "the test waits past the time a page may take")
        self.assertEqual(e2e.PAGE_SLOW_S, 10, "a page may take the 10 s it had before the longer wait")
        self.assertEqual(page.target, "T")
        self.assertEqual((page.opened["served_ms"], page.opened["looks"], page.opened["held_by"]), (12, 0, None))
        self.assertNotIn("failed", page.opened)
        self.assertEqual(timeline.items, [dict({"t": timeline.items[0]["t"], "what": "page"}, **page.opened)])

    def test_a_navigation_in_time_says_how_long_it_took_and_that_the_worker_served_every_look(self):
        events = []
        with self.served(events, answer(0.01)), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.3))
            opened = page.open(self.URL, timeout=5)
        self.assertTrue(300 <= opened["navigated_ms"] < 450, opened)
        self.assertGreaterEqual(opened["looks"], 2, "the test asked the worker for the page while it waited")
        self.assertEqual((opened["looks_failed"], opened["looks_slow"], opened["tries_failed"],
                          opened["first_failure"], opened["held_by"]), (0, 0, 0, None, "browser"))
        self.assertEqual(opened["slowest_look_ms"], 10)
        self.assertEqual(self.note(page), dict({"t": self.note(page)["t"], "what": "page"}, **opened))

    def test_a_navigation_in_time_during_which_the_worker_failed_records_which_failed_first(self):
        events = []
        with self.served(events, answer(0.01), answer(0.05, TIMED_OUT, 1, TIMED_OUT, 0.05)), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.3))
            opened = page.open(self.URL, timeout=5)
        self.assertEqual(opened["held_by"], "worker")
        self.assertEqual(opened["looks_failed"], opened["looks"])
        self.assertEqual(opened["tries_failed"], opened["looks"])
        self.assertGreaterEqual(opened["looks"], 2)
        self.assertEqual(opened["first_failure"]["why"], TIMED_OUT)
        self.assertTrue(0.05 < opened["first_failure"]["at"] < 0.3, opened)
        self.assertNotIn("failed", opened, "a page that opened in time does not fail the case")
        self.assertEqual(self.note(page)["held_by"], "worker", "the case's note says the worker failed meanwhile")

    def test_a_look_that_fails_then_gets_the_page_still_counts_against_the_worker(self):
        events = []
        retried = answer(0.3, None, 1, REFUSED, 0.05)
        with self.served(events, answer(0.01), retried), self.looks_every():
            opened = self.page(NavigatingCdp(events, after=0.5)).open(self.URL, timeout=5)
        self.assertEqual((opened["looks_failed"], opened["held_by"]), (0, "worker"))
        self.assertEqual(opened["tries_failed"], opened["looks"])
        self.assertEqual(opened["first_failure"]["why"], REFUSED)
        with self.served(events, answer(0.01), retried), self.looks_every():
            with self.assertRaises(AssertionError) as caught:
                self.page(NavigatingCdp(events, after=None)).open(self.URL, timeout=0.4)
        self.assertIn("the worker stopped answering", str(caught.exception))
        self.assertNotIn("the browser held", str(caught.exception))

    def test_looks_that_get_the_page_only_after_more_than_a_second_count_against_the_worker(self):
        self.assertEqual(e2e.LOOK_SLOW_S, 1.0)
        events = []
        slow_look = answer(e2e.LOOK_SLOW_S + 0.5)
        with self.served(events, answer(0.01), slow_look), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.5))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=5, slow=0.2)
        text = str(caught.exception)
        self.assertRegex(text, r"during the wait the worker served the page to the test only after more than 1 s in "
                               r"(\d+) of \1 requests \(the slowest in 1500 ms\): the worker was slow to answer$")
        self.assertNotIn("the browser held", text)
        note = self.note(page)
        self.assertGreaterEqual(note["looks"], 2)
        self.assertEqual((note["held_by"], note["looks_slow"], note["looks_failed"], note["tries_failed"],
                          note["slowest_served_ms"]), ("worker", note["looks"], 0, 0, 1500))
        with self.served(events, answer(0.01), answer(e2e.LOOK_SLOW_S)), self.looks_every():
            opened = self.page(NavigatingCdp(events, after=0.3)).open(self.URL, timeout=5)
        self.assertEqual((opened["looks_slow"], opened["held_by"]), (0, "browser"), "a look in 1 s is in time")
        timed_out = answer(e2e.WORKER_LOOK_S, TIMED_OUT, 1, TIMED_OUT, e2e.WORKER_LOOK_S)    # as a real one would
        with self.served(events, answer(0.01), timed_out, slow_look), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.5))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=5, slow=0.2)
        found = re.search(r"the worker did not serve the page to the test at 1 of its tries and never served it in 1 "
                          r"of (\d+) requests, the first failure 5\.\d s in \(" + re.escape(TIMED_OUT) + r"\), and "
                          r"served the page to the test only after more than 1 s in (\d+) of \1 requests \(the "
                          r"slowest in 1500 ms\): the worker stopped answering$", str(caught.exception))
        self.assertIsNotNone(found, str(caught.exception))
        self.assertEqual(int(found[2]), int(found[1]) - 1, "a request that got no page is not counted as slow")
        note = self.note(page)
        self.assertEqual((note["slowest_look_ms"], note["slowest_served_ms"]), (5000, 1500))

    def test_devtools_failing_during_the_navigation_keeps_what_the_worker_did_meanwhile(self):
        events = []
        closed = ConnectionError("DevTools Page.navigate: the connection closed")
        with self.served(events, answer(0.01), answer(0.05, TIMED_OUT, 1, TIMED_OUT, 0.05)), self.looks_every():
            page = self.page(FailingCdp(events, 0.3, closed))
            with self.assertRaises(ConnectionError):
                page.open(self.URL, timeout=5)
        note = self.note(page)
        self.assertEqual(note["failed"], "ConnectionError: DevTools Page.navigate: the connection closed")
        self.assertGreaterEqual(note["looks"], 2, note)
        self.assertEqual((note["looks_failed"], note["tries_failed"], note["held_by"], note["navigated_ms"]),
                         (note["looks"], note["looks"], "worker", None))
        self.assertEqual(note["first_failure"]["why"], TIMED_OUT)
        events = []
        refused = RuntimeError("DevTools Page.navigate: {'code': -32000, 'message': 'Cannot navigate'}")
        with self.served(events, answer(0.01)), self.looks_every():
            page = self.page(FailingCdp(events, 0.3, refused))
            with self.assertRaises(RuntimeError):
                page.open(self.URL, timeout=5)
        note = self.note(page)
        self.assertTrue(note["failed"].startswith("RuntimeError: DevTools Page.navigate:"), note)
        self.assertGreaterEqual(note["looks"], 2, note)
        self.assertEqual((note["looks_failed"], note["tries_failed"], note["held_by"]), (0, 0, "browser"))
        self.assertTrue(300 <= note["navigated_ms"] < 450, note)

    def test_the_navigation_is_timed_to_its_answer_not_to_the_end_of_a_look(self):
        events = []
        with self.served(events, answer(0.01), delay=0.5), self.looks_every(0.1):
            opened = self.page(NavigatingCdp(events, after=0.15)).open(self.URL, timeout=5)
        self.assertEqual(opened["looks"], 1, "the answer came while the test was asking the worker")
        self.assertTrue(150 <= opened["navigated_ms"] < 300, opened)

    def test_a_navigation_slower_than_a_page_may_take_fails_and_names_the_browser(self):
        events = []
        with self.served(events, answer(0.01)), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.5))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=5, slow=0.2)
        text = str(caught.exception)
        self.assertIn("the browser opened http://127.0.0.1:8791/ only after 0.5 s, more than the 0.2 s a page may "
                      "take", text)
        self.assertIn("the worker answered, the browser held the navigation", text)
        note = self.note(page)
        self.assertEqual((note["held_by"], note["failed"]), ("browser", text))
        self.assertTrue(500 <= note["navigated_ms"] < 650, note)

    def test_a_navigation_slower_than_a_page_may_take_fails_and_names_the_worker(self):
        events = []
        with self.served(events, answer(0.01), answer(0.05, TIMED_OUT, 1, TIMED_OUT, 0.05)), self.looks_every():
            page = self.page(NavigatingCdp(events, after=0.5))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=5, slow=0.2)
        text = str(caught.exception)
        self.assertIn("only after 0.5 s", text)
        self.assertRegex(text, r"the worker did not serve the page to the test at (\d+) of its tries and never served "
                               r"it in \1 of \1 requests, the first failure 0\.\d s in \(" + re.escape(TIMED_OUT) +
                               r"\): the worker stopped answering")
        self.assertIn("the worker had served the page to the test in 10 ms just before;", text)
        self.assertNotIn("the browser held", text)
        note = self.note(page)
        self.assertEqual((note["held_by"], note["served_tries_failed"], note["served_first_failure"]),
                         ("worker", 0, None))
        self.assertEqual(note["failed"], text)

    def test_a_worker_that_served_the_test_only_after_tries_that_got_no_page_fails_before_the_browser_is_asked(self):
        # The worker had answered /api/ping a moment before, so a try that gets no page is its fault, however soon
        # the page came after it. Asking the browser then would let a short outage of the worker pass.
        events = []
        with self.served(events, answer(0.3, None, 2, REFUSED, 0.0)):
            page = self.page(NavigatingCdp(events))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL)
        text = str(caught.exception)
        self.assertEqual(text, f"the worker served the page to the test only after 2 tries that got no page, the first "
                               f"0.0 s in ({REFUSED}), 0.3 s in all: it had answered /api/ping before, so a try that "
                               f"gets no page is a fault of the worker, and the browser was not asked to open "
                               f"http://127.0.0.1:8791/")
        self.assertEqual(events, [("served", self.URL, e2e.PAGE_LOAD_S)], "the browser was asked nothing")
        note = self.note(page)
        self.assertEqual((note["served_ms"], note["served_tries_failed"], note["served_first_failure"],
                          note["held_by"], note["failed"]), (300, 2, REFUSED, "worker", text))
        self.assertNotIn("navigated_ms", note)
        self.assertNotIn("looks", note)
        events = []
        with self.served(events, answer(0.01, None, 1, TIMED_OUT, 0.0), answer(0.01)), self.looks_every():
            with self.assertRaises(AssertionError) as caught:
                self.page(NavigatingCdp(events, after=0.3)).open(self.URL, timeout=5, slow=0.2)
        self.assertTrue(str(caught.exception).startswith("the worker served the page to the test only after 1 try "
                                                         f"that got no page, the first 0.0 s in ({TIMED_OUT}), 0.0 s "
                                                         "in all:"), str(caught.exception))
        self.assertNotIn("Page.navigate", events, "a page in 10 ms after one try is no excuse either")

    def test_a_real_worker_that_drops_the_tests_request_then_serves_it_fails_naming_the_worker(self):
        base, hits = self.local_worker()           # "/closed-then-page" closes the first connection, then serves
        events = []
        page = self.page(NavigatingCdp(events, after=0.05))
        with self.assertRaises(AssertionError) as caught:
            page.open(base + "/closed-then-page")
        text = str(caught.exception)
        self.assertRegex(text, r"^the worker served the page to the test only after 1 try that got no page, the first "
                               r"0\.\d s in \(RemoteDisconnected: [^)]*\), 0\.\d s in all: it had answered /api/ping "
                               r"before, so a try that gets no page is a fault of the worker, and the browser was not "
                               r"asked to open http://127\.0\.0\.1:\d+/closed-then-page$")
        self.assertEqual((events, hits["/closed-then-page"]), ([], 2), "the page came at the second try, and the "
                         "browser was asked nothing")
        note = self.note(page)
        self.assertEqual((note["served_tries_failed"], note["held_by"], note["failed"]), (1, "worker", text))
        self.assertIn("RemoteDisconnected", note["served_first_failure"])
        self.assertLess(note["served_ms"], 1000)

    def test_a_worker_slower_than_a_page_may_take_to_serve_the_test_fails_before_the_browser_is_asked(self):
        events = []
        with self.served(events, answer(e2e.PAGE_SLOW_S + 0.3)):
            page = self.page(NavigatingCdp(events))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL)
        text = str(caught.exception)
        self.assertEqual(text, "the worker served the page to the test only after 10.3 s, more than the 10 s a page "
                               "may take: the worker held it, so the browser was not asked to open "
                               "http://127.0.0.1:8791/")
        self.assertEqual(events, [("served", self.URL, e2e.PAGE_LOAD_S)], "the test waited past the limit, then "
                         "asked the browser nothing")
        note = self.note(page)
        self.assertEqual((note["served_ms"], note["held_by"], note["failed"]), (10300, "worker", text))
        self.assertNotIn("navigated_ms", note)
        events = []
        with self.served(events, answer(12.0, None, 40, REFUSED, 0.0)):
            with self.assertRaises(AssertionError) as caught:
                self.page(NavigatingCdp(events)).open(self.URL)
        self.assertIn(f"only after 12.0 s, more than the 10 s a page may take: the worker held it (40 tries got no "
                      f"page, the first 0.0 s in: {REFUSED}), so the browser was not asked", str(caught.exception))
        self.assertNotIn("Page.navigate", events)
        events = []
        with self.served(events, answer(e2e.PAGE_SLOW_S)):
            opened = self.page(NavigatingCdp(events)).open(self.URL)
        self.assertIn("Page.navigate", events, "a worker that took the 10 s a page may take is in time")
        self.assertNotIn("failed", opened)

    def test_a_real_worker_that_holds_the_tests_request_fails_naming_the_worker(self):
        base, hits = self.local_worker()           # "/slow" serves the page 1 s late
        events = []
        page = self.page(NavigatingCdp(events, after=0.05))
        with self.assertRaises(AssertionError) as caught:
            page.open(base + "/slow", timeout=5, slow=0.5)
        self.assertRegex(str(caught.exception), r"^the worker served the page to the test only after [12]\.\d s, more "
                                                r"than the 0\.5 s a page may take: the worker held it, so the browser "
                                                r"was not asked to open http://127\.0\.0\.1:\d+/slow$")
        self.assertEqual((events, hits["/slow"]), ([], 1))
        note = self.note(page)
        self.assertTrue(1000 <= note["served_ms"] < 3000, note)
        self.assertEqual(note["held_by"], "worker")
        self.assertEqual(note["failed"], str(caught.exception))

    def test_a_worker_that_does_not_serve_the_page_fails_before_the_browser_navigates(self):
        events = []
        with self.served(events, answer(30.0, REFUSED, 120, REFUSED, 0.0)):
            page = self.page(NavigatingCdp(events))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL)
        self.assertIn("the worker did not serve the page", str(caught.exception))
        self.assertIn("120 tries, the last: " + REFUSED, str(caught.exception))
        self.assertNotIn("Page.navigate", events)
        self.assertEqual((self.note(page)["failed"], self.note(page)["held_by"]), (str(caught.exception), "worker"))
        events = []                                     # a shorter wait, well under the 10 s a page may take
        with self.served(events, answer(0.5, REFUSED, 2, REFUSED, 0.0)):
            page = self.page(NavigatingCdp(events))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=0.5)
        self.assertEqual(str(caught.exception), f"the worker did not serve the page {self.URL} to the test within "
                                                f"0.5 s (2 tries, the last: {REFUSED}), so the browser could not open "
                                                "it either")
        self.assertEqual(events, [("served", self.URL, 0.5)])
        note = self.note(page)
        self.assertEqual((note["served_ms"], note["held_by"], note["failed"]), (500, "worker", str(caught.exception)))

    def test_a_worker_that_answers_with_an_error_fails_at_once(self):
        events = []
        with self.served(events, answer(0.002, "HTTP 500", 1, "HTTP 500", 0.002, wrong=True)):
            page = self.page(NavigatingCdp(events))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL)
        self.assertIn("it answered with HTTP 500, a fault of the worker, not slowness", str(caught.exception))
        self.assertNotIn("Page.navigate", events)
        self.assertEqual((self.note(page)["held_by"], self.note(page)["failed"]), ("worker", str(caught.exception)),
                         "an answer in 2 ms that is not the page is put on the worker, not on slowness")
        events = []
        began = time.monotonic()
        with self.served(events, answer(0.01), answer(0.002, "HTTP 500", 1, "HTTP 500", 0.002, wrong=True)), \
                self.looks_every():
            page = self.page(NavigatingCdp(events, after=None))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=5)
        self.assertLess(time.monotonic() - began, 1, "it does not wait for the deadline")
        self.assertRegex(str(caught.exception), r"the worker did not serve the page http://127\.0\.0\.1:8791/ to the "
                                                r"test 0\.\d s into the browser's navigation to it: it answered with "
                                                r"HTTP 500, a fault of the worker")
        self.assertEqual((self.note(page)["held_by"], self.note(page)["navigated_ms"]), ("worker", None))

    def test_a_late_navigation_while_the_worker_keeps_serving_names_the_browser(self):
        events = []
        with self.served(events, answer(0.01)), self.looks_every():
            page = self.page(NavigatingCdp(events, after=None))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL, timeout=0.3)
        text = str(caught.exception)
        self.assertIn("the browser did not open http://127.0.0.1:8791/ within 0 s", text)
        self.assertIn("the worker answered, the browser held the navigation", text)
        self.assertIn("the tab shows 'about:blank'", text)
        self.assertNotIn("stopped answering", text)
        note = self.note(page)
        self.assertEqual((note["navigated_ms"], note["held_by"], note["failed"]), (None, "browser", text))

    def test_a_late_navigation_while_the_worker_stops_serving_names_the_worker(self):
        events = []
        with self.served(events, answer(0.01), answer(0.05, TIMED_OUT, 1, TIMED_OUT, 0.05)), self.looks_every():
            with self.assertRaises(AssertionError) as caught:
                self.page(NavigatingCdp(events, after=None)).open(self.URL, timeout=0.3)
        text = str(caught.exception)
        self.assertRegex(text, r"the worker did not serve the page to the test at (\d+) of its tries and never served "
                               r"it in \1 of \1 requests, the first failure 0\.\d s in \(" + re.escape(TIMED_OUT) +
                               r"\): the worker stopped answering")
        self.assertNotIn("the browser held", text)

    def test_a_navigation_the_browser_gave_up_on_says_why(self):
        events = []
        with self.served(events, answer(0.01)):
            page = self.page(NavigatingCdp(events, result={"errorText": "net::ERR_CONNECTION_RESET"}))
            with self.assertRaises(AssertionError) as caught:
                page.open(self.URL)
        self.assertIn("the browser could not open http://127.0.0.1:8791/: net::ERR_CONNECTION_RESET",
                      str(caught.exception))
        self.assertEqual(self.note(page)["failed"], str(caught.exception))

    def test_the_worker_serving_the_page_is_timed_and_says_why_not(self):
        base, hits = self.local_worker()
        served = e2e.page_served(base + "/", 2)
        self.assertEqual((served.why, served.failed, served.first, served.wrong), (None, 0, None, False))
        self.assertLess(served.took, 2)
        for path, why in (("/json", "HTTP 200 with application/json"), ("/missing", "HTTP 404")):
            served = e2e.page_served(base + path, 2)
            self.assertEqual((served.why, served.wrong, served.failed, served.first), (why, True, 1, why))
            self.assertLess(served.took, 0.5, "an answer that is not the page is not asked again")
        served = e2e.page_served(base + "/500-then-page", 2)
        self.assertEqual((served.why, served.wrong), ("HTTP 500", True), "a later page does not hide the 500")
        self.assertEqual(hits["/500-then-page"], 1)
        served = e2e.page_served(base + "/closed-then-page", 2)
        self.assertEqual((served.why, served.failed, served.wrong), (None, 1, False))
        self.assertIn("RemoteDisconnected", served.first)
        self.assertLess(served.first_at, 0.1)
        self.assertEqual(hits["/closed-then-page"], 2, "a try without an answer is tried again")
        served = e2e.page_served(base + "/slow", 0.3)
        self.assertIn("timed out", served.why)
        self.assertEqual((served.failed, served.wrong), (1, False))
        self.assertGreater(served.first_at, 0.2, "the first failure is timed when it came, not when it was asked")
        with socket_bound() as port:                    # a port where nothing answers
            served = e2e.page_served(f"http://127.0.0.1:{port}/", 0.3)
        self.assertIn("refused", served.why.lower())
        self.assertGreaterEqual(served.failed, 2, "a refused connection is tried again until the time is up")
        self.assertIn("refused", served.first.lower())
        self.assertLess(served.first_at, 0.1, "the first of the refused tries, not the last")
        self.assertGreaterEqual(served.took, 0.3)
        self.assertFalse(served.wrong)


@contextlib.contextmanager
def socket_bound():
    """A local port that is bound and does not listen, so a connection to it is refused."""
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        yield s.getsockname()[1]


class OpenedPage:
    """An e2e.Page that opened (its "page" note in the timeline it was given) and then never sounds."""

    made = []

    def __init__(self, port, tracks, store=None, timeline=None):
        self.timeline = timeline
        OpenedPage.made.append(self)
        timeline.note("page", served_ms=5, navigated_ms=900, held_by=None)

    def wait_sounding(self, seconds):
        raise AssertionError(f"the page made no sound within {seconds} s")

    def close(self):
        pass


class ThePageNote(unittest.TestCase):
    """How the page opened reaches cache/e2e.log, and so the job log, even when what follows fails."""

    def saved(self, run):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "e2e.log"
            with mock.patch.object(e2e, "CASES_LOG", log), \
                    mock.patch.object(e2e, "Edge", return_value=types.SimpleNamespace(port=9222, stop=lambda: None)), \
                    mock.patch.object(e2e, "Page", OpenedPage):
                run()
            return [json.loads(text) for text in log.read_text(encoding="utf-8").splitlines()]

    def test_a_case_whose_setup_fails_after_the_page_opened_keeps_its_page_note(self):
        case = cases.VolumeRules("test_d1_a_hand_raise_at_full_gain_sets_the_level")
        case.keyboard = types.SimpleNamespace(release_all=lambda: None)
        case.observer = types.SimpleNamespace(wait_scalar=lambda scalar: {"db": -10.0, "scalar": scalar}, start={},
                                              latest=lambda: None)
        case.tracks = None

        def run():
            with mock.patch.object(cases.live, "api", return_value=(200, {"ok": True})), \
                    mock.patch.object(cases.live, "set_volume"):
                with self.assertRaises(AssertionError) as caught:
                    case.setUp()
                self.assertIn("the page made no sound", str(caught.exception))
                case.doCleanups()
        lines = self.saved(run)
        self.assertIs(OpenedPage.made[-1].timeline, case.timeline, "the page notes into the case's timeline")
        self.assertEqual([line.get("what", line.get("case")) for line in lines], [case.id(), "start", "page"])

    def test_the_class_check_keeps_its_page_note(self):
        def run():
            with self.assertRaises(AssertionError):
                cases.VolumeRules.check_the_runner()
        with mock.patch.object(cases.VolumeRules, "tracks", None, create=True):
            lines = self.saved(run)
        self.assertEqual([line.get("what", line.get("case")) for line in lines],
                         ["tests.exe.test_volume_e2e_live.VolumeRules.check_the_runner", "page"])


class NoInstallation(unittest.TestCase):
    """The exe hands its environment to the worker, and a worker that finds no ffmpeg installs one into the system
    unless MUSIC_NO_INSTALL is set (ffmpeg_tool.py). On the runner that installation outlived its worker and changed
    the runner under the retries that followed (#283), so every start of the exe sets it."""

    def test_the_variable_is_set_only_while_the_exe_starts(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MUSIC_NO_INSTALL", None)
            with live.no_install():
                self.assertEqual(os.environ["MUSIC_NO_INSTALL"], "1")
            self.assertNotIn("MUSIC_NO_INSTALL", os.environ)
            os.environ["MUSIC_NO_INSTALL"] = "kept"
            with live.no_install():
                self.assertEqual(os.environ["MUSIC_NO_INSTALL"], "1")
            self.assertEqual(os.environ["MUSIC_NO_INSTALL"], "kept")

    def test_every_start_of_the_exe_installs_nothing(self):
        seen = {}

        def started(name):
            def record(*args, **kwargs):
                seen[name] = os.environ.get("MUSIC_NO_INSTALL")
                return mock.Mock(returncode=0)
            return record

        worker = test_volume_live.ExeWorker
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MUSIC_NO_INSTALL", None)
            # setUpClass sets these on the class; the patches take them off again, so no later test sees them.
            with mock.patch.object(worker, "keyboard", create=True), \
                    mock.patch.object(worker, "keys_started", create=True), \
                    mock.patch.object(live, "stop_player"), \
                    mock.patch.object(live, "keys_log_lines", return_value=[]), \
                    mock.patch.object(live, "wait_until", return_value=True), mock.patch.object(live, "Keyboard"), \
                    mock.patch.object(test_volume_live.subprocess, "run", side_effect=started("ExeWorker")), \
                    mock.patch.object(live, "OrdinaryProcess", side_effect=started("e2e.start_player")):
                worker.setUpClass()
                e2e.start_player()
            self.assertNotIn("MUSIC_NO_INSTALL", os.environ)
        self.assertEqual(seen, {"ExeWorker": "1", "e2e.start_player": "1"})
        self.assertFalse({"keyboard", "keys_started"} & set(vars(worker)), "the test left state on the class")


if __name__ == "__main__":
    unittest.main()
