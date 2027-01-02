"""The page's pause and buffer reports reach the worker (#596, update module step 15, rules U1, U3 and U19 of #330).

The real server answers on a free port with the real page_bus; only the music (player.on_event) and the long poll's
wait are replaced, so a poll returns at once. Pages that send no report keep working as before, and still block a
pause moment (fail-safe).
"""
import http.client
import json
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlencode

import page_bus
import player
import server
import updates
from updater import rules

TABLES = ("_queues", "_seen", "_heard", "_skims", "_reports", "_paused", "_polls")


class Bus(unittest.TestCase):
    """page_bus alone, with its tables emptied around each test."""

    def setUp(self):
        self.saved = {name: dict(getattr(page_bus, name)) for name in TABLES}
        self.saved_lists = (page_bus._active[0], page_bus._claimed[0], page_bus._bye[0])
        for name in TABLES:
            getattr(page_bus, name).clear()
        page_bus._active[0], page_bus._bye[0] = None, None

    def tearDown(self):
        for name in TABLES:
            getattr(page_bus, name).clear()
            getattr(page_bus, name).update(self.saved[name])
        page_bus._active[0], page_bus._claimed[0], page_bus._bye[0] = self.saved_lists

    def open_page(self, pid, at=None):
        page_bus._seen[pid] = time.time() if at is None else at


class ParseReport(Bus):
    def test_valid_values_are_taken_from_a_query_or_a_body(self):
        self.assertEqual(page_bus.parse_report({"caps": ["1"], "paused": ["1"], "ahead_s": ["12.5"], "left_s": ["80"],
                                                "pos_s": ["3"]}),
                         {"caps": 1, "paused": True, "ahead_s": 12.5, "left_s": 80.0, "pos_s": 3.0})
        self.assertEqual(page_bus.parse_report({"caps": 2, "paused": False, "ahead_s": 0}),
                         {"caps": 2, "paused": False, "ahead_s": 0.0})

    def test_a_bad_value_is_left_out_and_the_rest_kept(self):
        bad = {"caps": ["x"], "paused": ["maybe"], "ahead_s": ["-1"], "left_s": ["nan"], "pos_s": ["1e9"]}
        self.assertEqual(page_bus.parse_report(bad), {})
        self.assertEqual(page_bus.parse_report({"caps": True, "paused": "1", "ahead_s": True, "left_s": "inf"}),
                         {"paused": True})
        self.assertEqual(page_bus.parse_report({"caps": 0}), {})
        self.assertEqual(page_bus.parse_report({"caps": 100}), {})
        self.assertEqual(page_bus.parse_report({"caps": 1.5}), {})
        self.assertEqual(page_bus.parse_report(None), {})
        self.assertEqual(page_bus.parse_report({"caps": [], "pos_s": []}), {})
        for word in ("true", "2", "yes", ""):
            self.assertEqual(page_bus.parse_report({"paused": word}), {}, word)

    def test_an_integer_too_large_for_a_float_is_no_report(self):
        self.assertEqual(page_bus.parse_report({"caps": 10 ** 400, "ahead_s": 10 ** 400, "pos_s": 1}),
                         {"pos_s": 1.0})


class Reports(Bus):
    def test_a_page_that_reports_its_pause_gives_since_when(self):
        self.open_page("a")
        before = time.time()
        page_bus.report("a", {"caps": 1, "paused": True, "ahead_s": 30.0})
        [(since, stalled)] = page_bus.pauses()
        self.assertGreaterEqual(since, before)
        self.assertFalse(stalled)
        page_bus.report("a", {"caps": 1, "paused": True})
        self.assertEqual(page_bus.pauses(), [(since, False)], "the pause keeps the time it began")
        page_bus.report("a", {"caps": 1, "paused": False})
        self.assertEqual(page_bus.pauses(), [(None, False)])
        self.assertEqual(page_bus.reports()["a"]["paused"], False)

    def test_a_page_that_sounds_after_its_pause_began_is_not_paused(self):
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": True})
        self.assertIsNotNone(page_bus.pauses()[0][0])
        page_bus._heard["a"] = page_bus._paused["a"] + 1
        self.assertEqual(page_bus.pauses(), [(None, False)])

    def test_a_poll_replaces_what_an_event_added(self):
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": False})
        page_bus.report("a", {"paused": True, "ahead_s": 9.0}, whole=False)
        page_bus.report("a", {"caps": 1})   # a poll without paused ends the pause
        self.assertNotIn("ahead_s", page_bus.reports()["a"])
        self.assertEqual(page_bus.pauses(), [(None, False)])

    def test_a_page_id_that_is_not_a_string_is_no_report(self):
        page_bus.report(["x"], {"caps": 1, "paused": True})
        page_bus.report(None, {"caps": 1})
        self.assertEqual(page_bus._reports, {})

    def test_a_page_that_comes_back_starts_a_new_pause(self):
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": True})
        page_bus._paused["a"] -= 500
        page_bus.forget("a")
        self.assertNotIn("a", page_bus._paused)
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": True})
        self.assertGreater(page_bus.pauses()[0][0], time.time() - 5)

    def test_a_page_that_never_reported_blocks_a_pause(self):
        self.open_page("old")
        self.open_page("new")
        page_bus.report("new", {"caps": 1, "paused": True})
        self.assertIn((None, False), page_bus.pauses())

    def test_a_poll_without_caps_withdraws_the_report(self):
        # A page swapped in place to a build that does not report keeps its id.
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": True})
        page_bus.report("a", {"paused": True})
        self.assertEqual(page_bus.pauses(), [(None, False)])
        self.assertEqual(page_bus.reports(), {})

    def test_an_event_updates_the_last_report_but_never_starts_one(self):
        self.open_page("a")
        page_bus.report("a", {"paused": True}, whole=False)
        self.assertEqual(page_bus.reports(), {})
        page_bus.report("a", {"caps": 1, "paused": False, "ahead_s": 40.0})
        page_bus.report("a", {"paused": True}, whole=False)
        self.assertEqual((page_bus.reports()["a"]["paused"], page_bus.reports()["a"]["ahead_s"]), (True, 40.0))
        self.assertIsNotNone(page_bus.pauses()[0][0])

    def test_a_page_that_reports_can_say_it_is_silent(self):
        self.open_page("a")
        self.assertEqual([r for _, r in page_bus.open_pages()], [False])
        page_bus.report("a", {"caps": 1, "paused": False})
        self.assertEqual([r for _, r in page_bus.open_pages()], [True])

    def test_a_closed_page_leaves_its_final_report(self):
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": False, "pos_s": 10.0})
        page_bus.forget("a", {"paused": True, "pos_s": 12.0})
        bye = page_bus.last_bye()
        self.assertEqual((bye["caps"], bye["paused"], bye["pos_s"]), (1, True, 12.0))
        self.assertEqual((page_bus.reports(), page_bus.pauses()), ({}, []))
        page_bus.forget("b")
        self.assertEqual(page_bus.last_bye()["pos_s"], 12.0, "a page that reported nothing leaves no goodbye")

    def test_a_page_gone_silent_is_no_longer_counted(self):
        self.open_page("a", at=time.time() - page_bus.SEEN_FOR - 1)
        page_bus._reports["a"], page_bus._paused["a"] = {"caps": 1, "paused": True, "at": 0}, 0.0
        self.assertEqual((page_bus.pauses(), page_bus.reports()), ([], {}))


class SameAsTheRules(Bus):
    def setUp(self):
        super().setUp()
        self.saved_clock = dict(updates._clock)
        self.saved_performed = updates._performed[0]

    def tearDown(self):
        updates._clock.clear()
        updates._clock.update(self.saved_clock)
        updates._performed[0] = self.saved_performed
        super().tearDown()

    def test_the_pause_moment_is_the_rules_one(self):
        now = time.time()
        cases = [[], [(now - 61, False)], [(now - 59, False)], [(now - 60, False)], [(now - 61, False), (None, False)],
                 [(now - 61, True)], [(now - 120, False), (now - 61, False)]]
        for started in (None, now - 30, now - 60, now - 61):
            updates._clock["started"] = started
            for pages in cases:
                with mock.patch.object(page_bus, "pauses", return_value=pages):
                    self.assertEqual(updates.pause_moment(now), rules.pause_moment(now, started, pages),
                                     (started, pages))

    def test_start_paused_is_the_rules_one(self):
        now = time.time()
        for performed in (None, {"kind": "lease", "at": now - 10, "moment": "pause"},
                          {"kind": "host_write", "at": now - 119, "moment": "pause"},
                          {"kind": "host_write", "at": now - 120, "moment": "pause"},
                          {"kind": "host_write", "at": now - 121, "moment": "pause"},
                          {"kind": "lease", "at": now - 10, "moment": "no_page"},
                          {"kind": "grant", "at": now - 10, "moment": "pause"}, {"kind": "lease", "moment": "pause"}):
            updates._performed[0] = performed
            self.assertEqual(updates.start_paused(now), rules.start_paused(now, performed), performed)

    def test_nothing_starts_paused_before_the_module_performs_swaps(self):
        self.assertIsNone(updates._performed[0])
        self.assertFalse(updates.start_paused())

    def test_a_reporting_page_makes_a_pause_moment_after_a_minute(self):
        updates._clock["started"] = time.time() - 600
        self.open_page("a")
        page_bus.report("a", {"caps": 1, "paused": True})
        self.assertEqual(updates.pause_moment(), "")
        page_bus._paused["a"] -= updates.PAUSE_FOR
        self.assertEqual(updates.pause_moment(), "pause")
        self.open_page("old")
        self.assertEqual(updates.pause_moment(), "", "a page that cannot report blocks it")


class Routes(Bus):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        super().setUp()
        self.timeouts = []
        for patcher in (mock.patch.object(player, "on_event"),
                        mock.patch.object(page_bus, "poll_command", side_effect=self.poll)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def poll(self, pid, timeout=25, sounds=False):
        page_bus._seen[pid] = time.time()
        self.timeouts.append(timeout)
        return None

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
            answer = conn.getresponse()
            return answer.status, answer.read().decode()
        finally:
            conn.close()

    def test_a_poll_carries_the_report_and_gets_start_paused(self):
        query = urlencode({"pid": "a", "caps": "1", "paused": "1", "ahead_s": "22.5", "left_s": "90", "pos_s": "7"})
        status, text = self.request("GET", "/api/cmd?" + query)
        self.assertEqual(status, 200)
        self.assertIs(json.loads(text)["start_paused"], False)
        self.assertEqual({k: v for k, v in page_bus.reports()["a"].items() if k not in ("at", "polled")},
                         {"caps": 1, "paused": True, "ahead_s": 22.5, "left_s": 90.0, "pos_s": 7.0})
        self.assertIsNotNone(page_bus.pauses()[0][0])

    def test_start_paused_is_what_the_module_says(self):
        with mock.patch.object(updates, "start_paused", return_value=True):
            _, text = self.request("GET", "/api/cmd?pid=a&caps=1")
        self.assertIs(json.loads(text)["start_paused"], True)

    def test_a_page_asking_as_it_starts_is_answered_at_once(self):
        """#599: a page left in the listener's pause asks with start=1 whether to start paused. It plays meanwhile,
        so the answer must not wait out the long poll; every other poll waits as before."""
        with mock.patch.object(updates, "start_paused", return_value=True):
            _, text = self.request("GET", "/api/cmd?pid=a&start=1&caps=1&paused=0")
            self.request("GET", "/api/cmd?pid=a&caps=1&paused=0")
            self.request("GET", "/api/cmd?pid=a&start=0")
        self.assertIs(json.loads(text)["start_paused"], True)
        self.assertEqual(self.timeouts, [0, 25, 25])

    def test_an_old_page_polls_as_before(self):
        status, text = self.request("GET", "/api/cmd?pid=old&playing=1")
        self.assertEqual(status, 200)
        self.assertEqual(set(json.loads(text)), {"cmd", "at", "got", "start_paused"})
        self.assertEqual(page_bus.reports(), {})
        self.assertEqual(page_bus.pauses(), [(None, False)])

    def test_a_bad_report_still_polls(self):
        status, _ = self.request("GET", "/api/cmd?pid=a&caps=x&paused=2&ahead_s=-3")
        self.assertEqual(status, 200)
        self.assertEqual(page_bus.reports(), {})

    def test_a_poll_that_says_paused_and_playing_in_one_clock_tick_is_playing(self):
        # Windows' clock moves in steps of about 16 ms: the pause and the sound get the same time.
        with mock.patch.object(page_bus.time, "time", return_value=1_800_000_000.0):
            self.request("GET", "/api/cmd?pid=a&caps=1&paused=1&playing=1")
            self.assertEqual(page_bus.pauses(), [(None, False)])
            self.request("GET", "/api/cmd?pid=b&caps=1&paused=0")
            self.request("POST", "/api/event", {"kind": "start", "pid": "b", "paused": True})
            self.assertEqual(page_bus.pauses(), [(None, False), (None, False)])

    def test_a_report_that_fails_never_stops_the_poll_or_the_event(self):
        with mock.patch.object(page_bus, "parse_report", side_effect=RuntimeError("bug")):
            status, _ = self.request("GET", "/api/cmd?pid=a&caps=1")
            self.assertEqual(status, 200)
            status, _ = self.request("POST", "/api/event", {"kind": "pause", "pid": "a"})
            self.assertEqual(status, 200)
        player.on_event.assert_called_once()

    def test_a_start_event_whose_page_id_is_not_a_string_is_still_recorded(self):
        status, _ = self.request("POST", "/api/event", {"kind": "start", "pid": ["x"]})
        self.assertEqual(status, 200)
        player.on_event.assert_called_once()

    def test_a_bad_body_never_loses_the_event_or_the_goodbye(self):
        self.request("GET", "/api/cmd?pid=a&caps=1&paused=0")
        huge = '{"kind": "pause", "pid": "a", "ahead_s": 1' + "0" * 400 + '}'
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/api/event", body=huge.encode(), headers={"Content-Type": "application/json"})
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()
        status, _ = self.request("POST", "/api/event", {"kind": "pause", "pid": ["x"], "paused": True})
        self.assertEqual(status, 200)
        self.assertEqual(player.on_event.call_count, 2)   # both events were recorded
        with mock.patch.object(page_bus, "parse_report", side_effect=RuntimeError("bug")):
            status, _ = self.request("POST", "/api/bye", {"pid": "a"})
        self.assertEqual(status, 200)
        self.assertNotIn("a", page_bus._seen)   # the page was forgotten all the same

    def test_an_event_and_a_goodbye_carry_the_report(self):
        self.request("GET", "/api/cmd?pid=a&caps=1&paused=0")
        status, _ = self.request("POST", "/api/event", {"kind": "pause", "pid": "a", "paused": True, "pos_s": 5})
        self.assertEqual(status, 200)
        self.assertEqual(page_bus.reports()["a"]["paused"], True)
        status, _ = self.request("POST", "/api/bye", {"pid": "a", "paused": True, "pos_s": 6})
        self.assertEqual(status, 200)
        self.assertEqual((page_bus.last_bye()["pos_s"], page_bus.reports()), (6.0, {}))


if __name__ == "__main__":
    unittest.main()
