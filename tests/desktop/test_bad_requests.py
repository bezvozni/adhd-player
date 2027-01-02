"""A malformed request to the worker gets an HTTP 400 answer, not a dropped connection (issue #149).

The real Handler runs on a free port. The routes it would reach are replaced by spies, so nothing touches the
music database, the page bus or the queue.
"""
import http.client
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

import server


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.route = MagicMock(return_value=None)
        routes = patch.dict(server.POST_ROUTES, {"/api/cmd": self.route})
        routes.start()
        self.addCleanup(routes.stop)

    def send(self, method, path, body=None, length=None):
        """Status and body of the answer. A dropped connection raises here (RemoteDisconnected or a timeout)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        try:
            conn.putrequest(method, path)
            if length is not None:
                conn.putheader("Content-Length", length)
            elif body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            response = conn.getresponse()
            return response.status, json.loads(response.read() or b"null")
        finally:
            conn.close()


class BadRequestTests(ServerCase):
    def test_a_post_body_that_is_not_a_json_object_gets_400(self):
        bodies = {"not json": b"not json", "array": b"[1]", "null": b"null", "number": b"7", "string": b'"cmd"',
                  "not utf-8": b'{"cmd":"\xff"}', "nested too deep": b"[" * 100000 + b"]" * 100000}
        for name, body in bodies.items():
            with self.subTest(body=name):
                status, answer = self.send("POST", "/api/cmd", body)
                self.assertEqual(status, 400)
                self.assertIn("error", answer)
        self.route.assert_not_called()

    def test_a_bad_content_length_gets_400(self):
        for length in ("-1", "abc", "1.5"):
            with self.subTest(length=length):
                status, answer = self.send("POST", "/api/cmd", length=length)
                self.assertEqual(status, 400)
                self.assertIn("error", answer)
        self.route.assert_not_called()

    def test_a_huge_content_length_gets_413_without_reading_the_body(self):
        # No body is sent: a server that tried to read n bytes would wait for them (or fail to allocate) instead (#248).
        for length in (str(server.MAX_POST_BYTES + 1), str(10 ** 12)):
            with self.subTest(length=length):
                status, answer = self.send("POST", "/api/cmd", length=length)
                self.assertEqual(status, 413)
                self.assertIn("error", answer)
        self.route.assert_not_called()
        body = b'{"cmd":"next","pad":"' + b"x" * (server.MAX_POST_BYTES - 30) + b'"}'
        self.assertLessEqual(len(body), server.MAX_POST_BYTES)
        self.assertEqual(self.send("POST", "/api/cmd", body), (200, {"ok": True}))

    def test_an_event_without_a_kind_gets_400_and_writes_nothing(self):
        # player.on_event would fail half way on kind.startswith or write a junk row into plays (issue #248).
        with patch.object(server.player, "on_event") as record, patch.object(server, "page_bus") as bus:
            for name, body in {"no kind": {"videoId": "trackid0001", "pid": "p1"}, "empty": {"kind": ""},
                               "blank": {"kind": "  "}, "null": {"kind": None}, "number": {"kind": 7},
                               "list": {"kind": ["start"]}, "object": {"kind": {"start": 1}}}.items():
                with self.subTest(body=name):
                    status, answer = self.send("POST", "/api/event", json.dumps(body).encode())
                    self.assertEqual(status, 400)
                    self.assertIn("error", answer)
            record.assert_not_called()
            self.assertEqual(bus.mock_calls, [])
            # Every kind the page sends still reaches the player (player.html: ev(...) and eventData(...)).
            kinds = ["start", "end", "early", "alt_x", "like", "stalled", "unplayable:150"]
            for kind in kinds:
                event = {"pid": "p1", "queue_id": 3, "videoId": "trackid0001", "kind": kind, "pos": 1.5, "dur": 200}
                self.assertEqual(self.send("POST", "/api/event", json.dumps(event).encode()), (200, {"ok": True}))
            self.assertEqual([c.args[0]["kind"] for c in record.call_args_list], kinds)

    def test_a_json_object_or_an_empty_body_still_reaches_the_route(self):
        self.assertEqual(self.send("POST", "/api/cmd", b'{"cmd":"next"}'), (200, {"ok": True}))
        self.assertEqual(self.send("POST", "/api/cmd", b""), (200, {"ok": True}))
        self.assertEqual(self.send("POST", "/api/cmd"), (200, {"ok": True}))
        self.assertEqual([c.args[1] for c in self.route.call_args_list], [{"cmd": "next"}, {}, {}])

    def test_a_bad_n_on_next_gets_400(self):
        with patch.object(server.player, "next_tracks", return_value=[]) as pick, \
                patch.object(server.player, "first_pick_answered"):
            for n in ("abc", "1.5", "2x"):
                with self.subTest(n=n):
                    status, answer = self.send("GET", "/api/next?n=" + n)
                    self.assertEqual(status, 400)
                    self.assertIn("error", answer)
            pick.assert_not_called()
            self.assertEqual(self.send("GET", "/api/next?n=2"), (200, []))
            self.assertEqual(pick.call_args.args, (2,))
            self.assertEqual(pick.call_args.kwargs['recent'], [])

    def test_next_passes_the_tracks_the_page_played_last(self):
        # The page's own ids, comma separated; empty parts and overlong ones are left out, and at most 50 pass (#392).
        with patch.object(server.player, "next_tracks", return_value=[]) as pick, \
                patch.object(server.player, "first_pick_answered"):
            long = "x" * 129
            self.send("GET", "/api/next?view=1&explore=1&v=c&recent=a,,b," + long + ",sc%3A1")
            self.assertEqual(pick.call_args.kwargs['recent'], ["a", "b", "sc:1"])
            self.send("GET", "/api/next?recent=" + ",".join(str(i) for i in range(80)))
            self.assertEqual(len(pick.call_args.kwargs['recent']), 50)

    def test_next_passes_the_spares_the_page_holds(self):
        # The spares beyond the options, left out of the answer (#478); empty and overlong parts dropped, at most 16.
        with patch.object(server.player, "next_tracks", return_value=[]) as pick, \
                patch.object(server.player, "first_pick_answered"):
            self.send("GET", "/api/next?view=1&explore=1&held=a,,b," + "x" * 129)
            self.assertEqual(pick.call_args.kwargs['held'], ["a", "b"])
            self.send("GET", "/api/next?held=" + ",".join(str(i) for i in range(40)))
            self.assertEqual(len(pick.call_args.kwargs['held']), 16)
            self.send("GET", "/api/next?view=1")
            self.assertEqual(pick.call_args.kwargs['held'], [])


class VolumeCommandRequests(ServerCase):
    """With the volume owner running, /api/cmd's real route hands volume commands to it; a bad one gets 400 and says
    that the owner answered, so the keys never fall back to lowering Windows themselves."""

    def setUp(self):
        import tempfile
        from tests.volume.owner_fakes import FakeBus, FakeEndpoint, Recorder
        from volume import owner as volume_owner
        super().setUp()
        self.route.side_effect = lambda h, body: server.post_cmd(h, body)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.owner = volume_owner.start(folder.name, endpoint_factory=FakeEndpoint, bus=FakeBus(None),
                                        record=Recorder(), legacy=None)
        self.addCleanup(self.owner.stop)

    def test_a_bad_hold_on_voldown_gets_400_with_volume_owner(self):
        for body in (b'{"cmd":"voldown"}', b'{"cmd":"voldown","hold":true}', b'{"cmd":"voldown","hold":-1}',
                     b'{"cmd":"voldown","hold":1.5}', b'{"cmd":"volcancel","hold":"a b"}',
                     b'{"cmd":"voldown","hold":1,"n":-2}', b'{"cmd":"voldown","hold":NaN}'):
            with self.subTest(body=body):
                status, answer = self.send("POST", "/api/cmd", body)
                self.assertEqual(status, 400)
                self.assertEqual(answer["volume"], "owner")
                self.assertIn("error", answer)
        self.assertIsNone(self.owner._hold_id)
        self.assertEqual(self.send("POST", "/api/cmd", b'{"cmd":"voldown","hold":1,"n":0}'),
                         (200, {"ok": True, "volume": "owner", "said": "lowering"}))


if __name__ == "__main__":
    unittest.main()
