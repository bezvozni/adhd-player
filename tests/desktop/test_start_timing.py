# -*- coding: utf-8 -*-
"""Issue #287: every track start leaves one worker log line that says how long it was silent and where the time went.
The page sends its record to POST /api/start-timing; the worker joins its own /api/next and /api/audio times."""
import io
import json
import re
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import music
import server
import start_timing

NOW = 1_800_000_000.0   # a fixed time.time() for the join tests


def fields(line):
    return re.findall(r"(\w+)=(\S+)", line)


def post(body):
    """POST /api/start-timing through the real handler; returns (status sent, lines logged)."""
    handler = MagicMock()
    handler.path = "/api/start-timing"
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    handler.headers = {"Content-Length": str(len(raw))}
    handler.rfile = io.BytesIO(raw)
    with patch.object(music, "log") as log:
        server.Handler.do_POST(handler)
    return handler._send.call_args.args[0], [call.args[0] for call in log.call_args_list]


def note(kind, started, ms, video_id="", source=""):
    """A request the worker answered (ms None: still running) at a fixed time."""
    entry = {"kind": kind, "v": video_id, "started": started, "ms": ms, "source": source}
    start_timing._notes.append(entry)
    return entry


class StartTimingLine(unittest.TestCase):
    def setUp(self):
        start_timing._notes.clear()
        self.addCleanup(start_timing._notes.clear)

    def test_one_line_per_record_with_the_fixed_tokens_in_order(self):
        status, lines = post({"pid": "p1", "cause": "early", "ended": "playing", "v": "sc:fixture", "silence_ms": 3433,
                              "named_ms": 3400, "worker_ms": 3344, "event_ms": 0, "next_ms": 3340, "next_calls": 1,
                              "load_ms": 3401, "audio_ms": 32, "preloaded": False, "ready": 0, "primed_ms": 0,
                              "storage": "local", "seek": False, "tries": 1, "empty": 0, "failed": 0, "skips": 0,
                              "page_ms": 64000, "left_at": time.time() * 1000 - 3433,
                              "title": "Fixture Song", "artists": "Fixture Artist"})
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1, "exactly one line for one record")
        line = lines[0]
        self.assertTrue(line.startswith("player: start silence_ms=3433 cause=early ended=playing "), line)
        self.assertNotIn("\n", line)
        self.assertEqual([key for key, _ in fields(line)], list(start_timing.LINE), "the tokens keep their order")
        values = dict(fields(line))
        self.assertEqual((values["named_ms"], values["worker_ms"], values["next_ms"], values["next_calls"]),
                         ("3400", "3344", "3340", "1"))
        self.assertEqual((values["pending"], values["fail"]), ("-", "-"), "an empty value is '-'")
        self.assertEqual((values["preloaded"], values["ready"], values["storage"], values["served"], values["v"]),
                         ("false", "0", "local", "none", "sc:fixture"))
        self.assertNotIn("Fixture", line, "the line names no title and no artist")

    def test_garbage_writes_nothing_or_a_cleaned_line(self):
        for body in ({"silence_ms": "x"}, {"silence_ms": -5}, {"silence_ms": 1e9}, {"silence_ms": True}, {},
                     {"cause": "first"}):
            self.assertEqual(post(body)[1], [], body)
        self.assertEqual(post(b'{"silence_ms": NaN}')[1], [])
        self.assertEqual(post(b'{"silence_ms": Infinity}')[1], [])
        self.assertEqual(post(b'not json')[1], [])
        _, lines = post({"silence_ms": 12, "cause": "end\nplayer: first sound 1 ms", "ended": "gone",
                         "v": "sc:x y\nplayer: forged", "fail": "Unsupported local file format and more words",
                         "named_ms": -1, "tries": "2", "ready": 9, "preloaded": "yes", "storage": "local disk\r\n"})
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertNotIn("\n", line)
        self.assertNotIn("\r", line)
        values = dict(fields(line))
        self.assertEqual(len(fields(line)), len(start_timing.LINE), "nothing in the body adds a token")
        self.assertEqual((values["cause"], values["ended"], values["named_ms"], values["tries"], values["ready"],
                          values["preloaded"]), ("-", "-", "-", "-", "-", "-"))
        self.assertEqual(values["v"], "sc:x_y_player:_forged")
        self.assertEqual(values["fail"], "Unsupported_local_file_format_")
        self.assertEqual(values["storage"], "local_disk_")

    def test_the_record_never_waits_for_the_music_lock(self):
        answered = threading.Event()

        def send():
            post({"silence_ms": 100, "cause": "end", "ended": "playing"})
            answered.set()
        with music._lock:   # a writer holds the database lock for as long as it likes
            threading.Thread(target=send, daemon=True).start()
            self.assertTrue(answered.wait(5), "the beacon is answered while music._lock is held")


    def test_up_s_is_the_worker_age_on_the_monotonic_start_clock(self):
        # server.WORKER_STARTED is a time.monotonic() reading since #89, so the route measures the age on that clock
        # too: on the wall clock up_s would come out as decades.
        with patch.object(server, "WORKER_STARTED", time.monotonic() - 42):
            status, lines = post({"silence_ms": 100, "cause": "end", "ended": "playing"})
        self.assertEqual(status, 200)
        self.assertEqual(int(dict(fields(lines[0]))["up_s"]), 42)

class KeyLine(unittest.TestCase):
    """Issue #445: every skip key command the page gets leaves one 'player: key' line: what the page did with it and
    how long it took from the press to the worker and on to the page."""

    def test_one_line_per_key_command_with_the_fixed_tokens_in_order(self):
        with patch.object(server, "WORKER_STARTED", time.monotonic() - 9):
            status, lines = post({"kind": "key", "pid": "p1", "cmd": "altx", "did": "restore", "at": 1_800_000_000_000,
                                  "got": 1_800_000_002_625, "page": 1_800_000_002_640, "gap_ms": 812, "v": "sc:abc"})
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("player: key "))
        self.assertEqual([key for key, _ in fields(lines[0])], list(start_timing.KEY_LINE))
        self.assertEqual(dict(fields(lines[0])), {"cmd": "altx", "did": "restore", "via": "worker", "press_ms": "2640",
                                                  "to_worker_ms": "2625", "to_page_ms": "15", "gap_ms": "812", "up_s": "9",
                                                  "v": "sc:abc"})

    def test_a_press_through_the_exe_window_and_its_twin_from_the_worker(self):
        # #540: the exe's key window hands the page the press at once, with no worker stamp; the worker's copy comes
        # later and is dropped, and its line says how long the worker kept it.
        status, lines = post({"kind": "key", "cmd": "altx", "did": "skip", "via": "window", "at": 1_800_000_000_000,
                              "got": None, "page": 1_800_000_000_004, "v": "sc:abc"})
        self.assertEqual(status, 200)
        values = dict(fields(lines[0]))
        self.assertEqual((values["via"], values["press_ms"], values["to_worker_ms"], values["to_page_ms"]),
                         ("window", "4", "-", "-"))
        status, lines = post({"kind": "key", "cmd": "altx", "did": "twin", "via": "worker", "at": 1_800_000_000_000,
                              "got": 1_800_000_001_657, "page": 1_800_000_001_700, "v": "sc:abc"})
        values = dict(fields(lines[0]))
        self.assertEqual((values["did"], values["via"], values["to_worker_ms"]), ("twin", "worker", "1657"))
        self.assertEqual(dict(fields(post({"kind": "key", "cmd": "altx", "did": "skip", "via": "pipe\nx"})[1][0]))["via"],
                         "worker", "an unknown way is the worker's, the only one before #540")

    def test_the_held_skip_key(self):
        # #544: a hold leaves a line for its start and its end; the skim's steps leave none.
        for cmd, did in (("skimstart", "skim"), ("skimstart", "pause"), ("skimstop", "stop"), ("skimstop", "twin")):
            status, lines = post({"kind": "key", "cmd": cmd, "did": did, "at": 1_800_000_000_000,
                                  "got": 1_800_000_000_200, "page": 1_800_000_000_210, "v": "sc:abc"})
            self.assertEqual(status, 200)
            self.assertEqual((dict(fields(lines[0]))["cmd"], dict(fields(lines[0]))["did"]), (cmd, did))

    def test_a_skip_taken_back(self):
        # #575: right Ctrl in a shortcut sends altxundo; its line says whether it took the skip back, and an altx whose
        # undo came first says it was dropped.
        for cmd, did in (("altxundo", "undo"), ("altxundo", "empty"), ("altx", "undone")):
            status, lines = post({"kind": "key", "cmd": cmd, "did": did, "at": 1_800_000_000_000,
                                  "got": 1_800_000_000_200, "page": 1_800_000_000_210, "v": "sc:abc"})
            self.assertEqual(status, 200)
            self.assertEqual((dict(fields(lines[0]))["cmd"], dict(fields(lines[0]))["did"]), (cmd, did))

    def test_a_press_kept_for_a_track_that_has_not_sounded(self):
        # #479: the page keeps a press while a skip waits for its track, and skips that track once it sounds.
        status, lines = post({"kind": "key", "cmd": "altx", "did": "later", "at": 1_800_000_000_800,
                              "got": 1_800_000_000_900, "page": 1_800_000_000_910, "gap_ms": 800, "v": "sc:abc"})
        self.assertEqual(status, 200)
        self.assertEqual(dict(fields(lines[0]))["did"], "later")

    def test_an_older_keys_py_without_a_press_time_and_garbage(self):
        status, lines = post({"kind": "key", "cmd": "altx", "did": "skip", "at": None, "got": 5_000, "page": 5_040})
        self.assertEqual(status, 200)
        values = dict(fields(lines[0]))
        self.assertEqual((values["to_worker_ms"], values["to_page_ms"], values["gap_ms"]), ("-", "40", "-"))
        self.assertEqual(post({"kind": "key", "cmd": "altx", "did": "maybe"})[0], 400, "an unknown outcome: no line")
        # A press that came first and reached the page second keeps its negative gap: that is the evidence.
        self.assertEqual(dict(fields(post({"kind": "key", "cmd": "altx", "did": "skip", "gap_ms": -800})[1][0]))["gap_ms"],
                         "-800")
        self.assertEqual(dict(fields(post({"kind": "key", "cmd": "altx", "did": "skip", "gap_ms": -2e8})[1][0]))["gap_ms"],
                         "-")
        status, lines = post({"kind": "key", "cmd": "alt x\nplayer: start", "did": "waiting", "got": 10, "page": 4,
                              "at": True})
        values = dict(fields(lines[0]))
        self.assertEqual((values["to_page_ms"], values["to_worker_ms"]), ("-", "-"), "a negative or boolean time is no time")
        self.assertNotIn("\n", lines[0])


class KeyCommandStamps(unittest.TestCase):
    """Issue #445: the worker passes the keys' press time (at) and its own receipt time (got) to the page with the
    command, so the page judges a quick second tap by when the keys were pressed."""

    def setUp(self):
        import page_bus
        self.page_bus = page_bus
        page_bus._queues.clear(); page_bus._seen.clear(); page_bus._active[0] = None
        page_bus._queues["p1"] = __import__("queue").Queue(); page_bus._seen["p1"] = time.time(); page_bus._active[0] = "p1"

    def tearDown(self):
        self.page_bus._queues.clear(); self.page_bus._seen.clear(); self.page_bus._active[0] = None

    def cmd(self, body):
        handler = MagicMock()
        with patch.object(server.volume_owner, "running", return_value=None):
            server.post_cmd(handler, body)
        command = self.page_bus.poll_command("p1", timeout=0)
        got = MagicMock()
        with patch.object(self.page_bus, "poll_command", return_value=command):
            server.get_cmd(got, {"pid": ["p1"]})
        return got._json.call_args.args[0]

    def test_press_time_and_receipt_go_to_the_page(self):
        before = int(time.time() * 1000)
        answer = self.cmd({"cmd": "altx", "at": 1_800_000_000_123})
        self.assertEqual((answer["cmd"], answer["at"]), ("altx", 1_800_000_000_123))
        self.assertGreaterEqual(answer["got"], before)

    def test_no_or_bad_press_time_sends_only_the_receipt(self):
        for at in (None, "soon", float("nan"), True):
            answer = self.cmd({"cmd": "altx", "at": at})
            self.assertEqual(answer["cmd"], "altx")
            self.assertIsNone(answer["at"])
            self.assertIn("got", answer)

    def test_yield_and_an_empty_poll_keep_their_shape(self):
        got = MagicMock()
        with patch.object(self.page_bus, "poll_command", return_value=None):
            server.get_cmd(got, {"pid": ["p1"]})
        self.assertEqual(got._json.call_args.args[0], {"cmd": None, "at": None, "got": None, "start_paused": False})


class StallLine(unittest.TestCase):
    """Issue #371: a track that had sounded and then stood still leaves one 'player: stall' line."""

    def test_one_line_per_stall_with_the_fixed_tokens_in_order(self):
        with patch.object(server, "WORKER_STARTED", time.monotonic() - 7):
            status, lines = post({"kind": "stall", "pid": "p1", "v": "sc:abc", "ended": "playing", "stall_ms": 3012.4,
                                  "at_ms": 1730, "after_ms": 1800, "held": False})
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("player: stall "))
        self.assertEqual([key for key, _ in fields(lines[0])], list(start_timing.STALL_LINE))
        values = dict(fields(lines[0]))
        self.assertEqual((values["stall_ms"], values["ended"], values["at_ms"], values["after_ms"], values["held"],
                          values["up_s"], values["v"]), ("3012", "playing", "1730", "1800", "false", "7", "sc:abc"))

    def test_garbage_writes_nothing_or_a_cleaned_line(self):
        self.assertEqual(post({"kind": "stall", "ended": "playing"})[0], 400, "no stall_ms: not a stall record")
        self.assertEqual(post({"kind": "stall", "stall_ms": -5})[0], 400)
        status, lines = post({"kind": "stall", "stall_ms": 900, "ended": "forever", "held": "yes",
                              "v": "x y\nplayer: start forged", "at_ms": "1"})
        self.assertEqual(status, 200)
        values = dict(fields(lines[0]))
        self.assertEqual((values["ended"], values["held"], values["at_ms"]), ("-", "-", "-"))
        self.assertNotIn("\n", lines[0])
        self.assertEqual(values["v"], "x_y_player:_start_forged", "no space or line break: one line, one token")

    def test_a_start_record_is_still_a_start_line(self):
        status, lines = post({"silence_ms": 100, "cause": "end", "ended": "playing", "stall_ms": 5})
        self.assertEqual(status, 200)
        self.assertTrue(lines[0].startswith("player: start "))


class VideoLine(unittest.TestCase):
    """Issue #497: each video of the track card leaves one 'player: video' line: how long it took to be shown in the
    window, or how it went before that."""

    def test_one_line_per_video_with_the_fixed_tokens_in_order(self):
        with patch.object(server, "WORKER_STARTED", time.monotonic() - 5):
            status, lines = post({"kind": "video", "pid": "p1", "v": "sc:abc", "screen": "clip", "ended": "shown",
                                  "frame": 1, "at_s": 2, "made_ms": 40.2, "ready_ms": 1400, "playing_ms": 2600,
                                  "end_ms": 9100, "lines": 720})
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("player: video "))
        self.assertEqual([key for key, _ in fields(lines[0])], list(start_timing.VIDEO_LINE))
        self.assertEqual(dict(fields(lines[0])), {"screen": "clip", "ended": "shown", "frame": "1", "at_s": "2",
                                                  "made_ms": "40", "ready_ms": "1400", "playing_ms": "2600", "end_ms": "9100",
                                                  "lines": "720", "up_s": "5", "v": "sc:abc"})

    def test_a_video_that_never_showed_and_garbage(self):
        status, lines = post({"kind": "video", "screen": "live", "ended": "left", "made_ms": 10, "ready_ms": None, "end_ms": 2100})
        self.assertEqual(status, 200)
        values = dict(fields(lines[0]))
        self.assertEqual((values["ended"], values["ready_ms"], values["end_ms"]), ("left", "-", "2100"),
                         "a video left before it was shown says how long it had")
        self.assertEqual(post({"kind": "video", "screen": "lyrics", "ended": "shown"})[0], 400, "only the two videos")
        self.assertEqual(post({"kind": "video", "screen": "clip", "ended": "forever"})[0], 400)
        status, lines = post({"kind": "video", "screen": "clip", "ended": "poor", "v": "a b\nplayer: start x"})
        self.assertNotIn("\n", lines[0])


class FramesLine(unittest.TestCase):
    """Issue #569: each change of track leaves one 'player: frames' line: how the listener's own window drew it."""

    def test_one_line_per_change_with_the_fixed_tokens_in_order(self):
        with patch.object(server, "WORKER_STARTED", time.monotonic() - 7):
            status, lines = post({"kind": "frames", "pid": "p1", "cause": "skip", "span_ms": 2004, "frames": 98, "late": 11,
                                  "worst_ms": 121.6, "first_ms": 64, "press_ms": 231, "busy_ms": 410, "script_ms": 150,
                                  "layout_ms": 220, "top": "renderTrackStage:track-stage.js", "size": "400x1040",
                                  "long": "310+140r2s0b88,-20+70r60s1b20", "loads": "f12+300,i40,i-3+51",
                                  "dpr": 150, "shown": True, "v": "sc:abc"})
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("player: frames "))
        self.assertEqual([key for key, _ in fields(lines[0])], list(start_timing.FRAMES_LINE))
        self.assertEqual(dict(fields(lines[0])), {"cause": "skip", "span_ms": "2004", "frames": "98", "late": "11", "worst_ms": "122",
                                                  "first_ms": "64", "press_ms": "231", "busy_ms": "410",
                                                  "script_ms": "150", "layout_ms": "220",
                                                  "top": "renderTrackStage:track-stage.js",
                                                  "long": "310+140r2s0b88,-20+70r60s1b20", "loads": "f12+300,i40,i-3+51",
                                                  "size": "400x1040",
                                                  "dpr": "150", "shown": "true", "up_s": "7", "v": "sc:abc"})

    def test_a_hidden_window_a_browser_without_long_frames_and_garbage(self):
        status, lines = post({"kind": "frames", "cause": "end", "frames": 0, "late": 0, "worst_ms": 0, "first_ms": None,
                              "busy_ms": None, "shown": False, "size": "1x1"})
        self.assertEqual(status, 200)
        values = dict(fields(lines[0]))
        self.assertEqual((values["first_ms"], values["busy_ms"], values["shown"]), ("-", "-", "false"))
        self.assertEqual(post({"kind": "frames", "cause": "nope"})[0], 400, "an unknown cause: no line")
        self.assertEqual(dict(fields(post({"kind": "frames", "cause": "restore"})[1][0]))["cause"], "restore")
        status, lines = post({"kind": "frames", "cause": "skip", "size": "4 x 4\nplayer: start", "top": "a b\nc",
                              "late": -3})
        values = dict(fields(lines[0]))
        self.assertEqual((values["size"], values["top"], values["late"]), ("-", "a_b_c", "-"))
        self.assertNotIn("\n", lines[0])

    def test_long_frames_and_loads_are_listed_or_left_out(self):
        # #587: when in the 2 s each long frame came, and what the page loaded meanwhile
        values = dict(fields(post({"kind": "frames", "cause": "skip", "long": "", "loads": ""})[1][0]))
        self.assertEqual((values["long"], values["loads"]), ("none", "none"), "looked and found none")
        values = dict(fields(post({"kind": "frames", "cause": "skip"})[1][0]))
        self.assertEqual((values["long"], values["loads"]), ("-", "-"), "a browser that cannot tell")
        for long, loads in (("310+140 r2", "f 1+2"), ("1+2r3s4b5", "x1+2"), (",".join(["1+2r3s4b5"] * 5), "f1+2,"),
                            (5, ["f1+2"])):
            values = dict(fields(post({"kind": "frames", "cause": "skip", "long": long, "loads": loads})[1][0]))
            self.assertEqual(values["loads"], "-", loads)
            self.assertEqual(values["long"], "1+2r3s4b5" if long == "1+2r3s4b5" else "-", long)


class WorkerJoin(unittest.TestCase):
    def setUp(self):
        start_timing._notes.clear()
        self.addCleanup(start_timing._notes.clear)

    def join(self, **body):
        body.setdefault("silence_ms", 24000)
        body.setdefault("left_at", NOW * 1000)
        line = start_timing.record(body, now=NOW + body["silence_ms"] / 1000, up_s=312)
        return dict(fields(line))

    def test_a_slow_next_that_began_before_the_leave_counts(self):
        # The 3 s refill asked 2 s before the leave; the worker answered 23 s into the silence.
        note("next", NOW - 2, 25000)
        values = self.join()
        self.assertEqual(values["srv_next_calls"], "1")
        self.assertGreaterEqual(int(values["srv_next_ms"]), 23000)
        self.assertEqual(values["srv_next_open"], "0")
        self.assertEqual(values["up_s"], "312")

    def test_answers_outside_the_silence_do_not_count(self):
        note("next", NOW - 10, 1000)            # answered 9 s before the leave
        note("next", NOW + 30, 500)             # asked after the first sound
        note("next", NOW + 1, 900)              # inside: counts
        values = self.join()
        self.assertEqual((values["srv_next_calls"], values["srv_next_ms"]), ("1", "900"))

    def test_next_counts_only_until_the_track_was_named(self):
        note("next", NOW + 1, 900)              # the page waited for this one
        note("next", NOW + 5, 700)              # the refill after the track was named, while its audio loaded
        values = self.join(named_ms=2000)
        self.assertEqual((values["srv_next_calls"], values["srv_next_ms"]), ("1", "900"))

    def test_an_unanswered_next_is_still_open_at_the_worker(self):
        note("next", NOW + 0.01, None)
        values = self.join(silence_ms=7000, ended="closed", pending="next")
        self.assertEqual((values["pending"], values["srv_next_open"], values["srv_next_calls"]), ("next", "1", "1"))
        self.assertGreaterEqual(int(values["srv_next_ms"]), 6900)

    def test_served_names_where_the_track_audio_came_from(self):
        note("audio", NOW + 3.4, 55, "sc:fixture", "disk")
        note("audio", NOW + 3.5, 5, "sc:fixture", "ram")   # a later range request of the same track
        note("audio", NOW + 3.4, 999, "sc:other", "drive")
        values = self.join(silence_ms=3600, v="sc:fixture")
        self.assertEqual((values["served"], values["arrived_ms"]), ("disk:55", "3400"))
        self.assertEqual(self.join(v="sc:fresh", preloaded=True)["served"], "before",
                         "no request in the silence: the element had the audio already")
        self.assertEqual(self.join(v="sc:fresh", preloaded=False)["served"], "none")

    def test_a_late_beacon_still_finds_its_requests(self):
        note("next", NOW + 1, 4000)
        body = {"silence_ms": 6000, "left_at": NOW * 1000, "cause": "early"}
        values = dict(fields(start_timing.record(body, now=NOW + 36, up_s=900)))   # arrived 30 s after first sound
        self.assertEqual((values["srv_next_calls"], values["late_ms"]), ("1", "30000"))

    def test_without_a_usable_left_at_the_silence_ends_on_arrival(self):
        note("next", NOW - 3, 2000)
        values = dict(fields(start_timing.record({"silence_ms": 4000, "left_at": "x"}, now=NOW, up_s=1)))
        self.assertEqual((values["srv_next_calls"], values["late_ms"]), ("1", "-"))


class WorkerNotes(unittest.TestCase):
    def setUp(self):
        start_timing._notes.clear()
        self.addCleanup(start_timing._notes.clear)

    def test_next_notes_its_own_time(self):
        handler = MagicMock()
        handler._json.side_effect = lambda body: body
        with patch.object(server.player, "next_tracks", side_effect=lambda *a, **k: time.sleep(0.05) or []), \
                patch.object(server.player, "first_pick_answered"):
            server.get_next(handler, {})
        (kind, ms), = [(n["kind"], n["ms"]) for n in start_timing._notes]
        self.assertEqual(kind, "next")
        self.assertGreaterEqual(ms, 40)

    def test_audio_notes_where_its_bytes_came_from(self):
        db = MagicMock()
        db.__enter__.return_value = MagicMock()
        cloud = {"name": "f.m4a", "file_id": "synthetic", "size": 3, "sha256": "0" * 64}
        cases = [("local", None, "/no/such/file"), ("missing", None, None), ("ram", cloud, None), ("disk", cloud, None),
                 ("drive", cloud, None)]
        for source, found, path in cases:
            start_timing._notes.clear()
            with patch.object(server, "_read_only_db", return_value=db), \
                    patch.object(server.drive_audio, "lookup", return_value=found), \
                    patch.object(server.drive_audio, "primary", return_value=False), \
                    patch.object(server.local_audio, "audio_path", return_value=path), \
                    patch.object(server.drive_audio.RAM, "contains", return_value=source == "ram"), \
                    patch.object(server.drive_audio, "on_disk", return_value=source == "disk"), \
                    patch.object(server.drive_audio.RAM, "get", return_value=b"abc"), \
                    patch.object(server.drive_audio, "serve"), patch.object(server, "serve_local_file"):
                server.get_audio(MagicMock(), {"v": ["sc:fixture"]})
            self.assertEqual([(n["kind"], n["v"], n["source"]) for n in start_timing._notes],
                             [("audio", "sc:fixture", source)], source)
            self.assertIsNotNone(start_timing._notes[0]["ms"], "the bytes were ready: the note is closed")


if __name__ == "__main__":
    unittest.main()
