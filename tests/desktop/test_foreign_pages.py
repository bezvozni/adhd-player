"""Only the player itself drives the local API: another web page gets 403, the page, the exe and the keys still work.

Every test talks to the real server (server.Handler on a free port) with the headers each caller sends. The routes'
own work is replaced by mocks, so a request that gets through is seen without touching the music or the volume.
"""
import http.client
import json
import threading
import unittest
from unittest import mock

import page_bus
import player
import server
import updates
import volume_events

SKIP = json.dumps({"cmd": "next"})


class LocalApi(unittest.TestCase):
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
        self.rate = mock.Mock(return_value=None)
        for patcher in (mock.patch.object(page_bus, "send", return_value=True),
                        mock.patch.object(page_bus, "poll_command", return_value=None),
                        mock.patch.object(page_bus, "sounding"),
                        mock.patch.object(page_bus, "set_active"),
                        mock.patch.object(player, "on_event"),
                        mock.patch.object(page_bus, "forget"),
                        mock.patch.object(volume_events, "set_volume", return_value={"volume": 100}),
                        mock.patch.object(updates, "apply", return_value={"applied": True}),
                        mock.patch.object(page_bus, "alive", return_value={"active": None, "pages": 0}),
                        # /api/rate holds player.on_rate itself, so the route is replaced rather than the function.
                        mock.patch.dict(server.POST_ROUTES, {"/api/rate": self.rate})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def page(self, host="127.0.0.1", port=None, mode="cors"):
        """What the player page's fetch and sendBeacon send: its own Origin and a same-origin mark."""
        port = port or self.port
        return {"Host": f"{host}:{port}", "Origin": f"http://{host}:{port}", "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": "empty", "Content-Type": "application/json"}


class ForeignPages(LocalApi):
    def assertRefused(self, method, path, headers, body=None):
        status, text = self.ask(method, path, headers, body)
        self.assertEqual(status, 403, (method, path, headers))
        self.assertEqual(json.loads(text), {"error": "player origin required"})

    def test_a_foreign_page_cannot_skip_like_or_set_the_volume(self):
        # A plain form-like POST: text/plain needs no CORS preflight, so the browser sends it straight away.
        evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors",
                "Content-Type": "text/plain"}
        self.assertRefused("POST", "/api/cmd", evil, SKIP)
        self.assertRefused("POST", "/api/rate", evil, json.dumps({"videoId": "x", "rating": "LIKE"}))
        self.assertRefused("POST", "/api/volume", evil, json.dumps({"level": 100}))
        page_bus.send.assert_not_called()
        self.rate.assert_not_called()
        volume_events.set_volume.assert_not_called()

    def test_a_foreign_page_cannot_read_or_drive_the_volume_owner(self):
        import tempfile
        import time
        from tests.volume.owner_fakes import FakeBus, FakeEndpoint, Recorder
        from volume import owner as volume_owner
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        owner = volume_owner.start(folder.name, endpoint_factory=FakeEndpoint, bus=FakeBus("p1"), record=Recorder(),
                                   legacy=None)
        self.addCleanup(owner.stop)
        evil = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors",
                "Content-Type": "text/plain"}
        report = {"pid": "p1", "gen": "g1", "protocol": 2, "sounding": True, "appliedGainDb": 0.0}
        self.assertRefused("GET", "/api/volume/state?token=", {"Sec-Fetch-Site": "cross-site",
                                                               "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"})
        self.assertRefused("POST", "/api/volume/page", evil, json.dumps(report))
        self.assertRefused("POST", "/api/cmd", evil, json.dumps({"cmd": "voldown", "hold": 1}))
        self.assertRefused("POST", "/api/volume", evil, json.dumps({"db": 0}))
        time.sleep(0.3)
        self.assertEqual(owner._reports, {})
        self.assertIsNone(owner._hold_id)
        self.assertFalse(owner.snapshot()["lead"])

    def test_the_foreign_origin_alone_is_enough_to_refuse(self):
        # An older browser sends no Sec-Fetch-* headers; the Origin still tells another page from the player.
        for origin in ("https://evil.example", f"http://evil.example:{self.port}", "http://127.0.0.1:5173"):
            self.assertRefused("POST", "/api/cmd", {"Origin": origin, "Content-Type": "text/plain"}, SKIP)
        page_bus.send.assert_not_called()

    def test_a_sandboxed_frame_or_data_page_cannot_start_an_update(self):
        # Such a page sends Origin "null"; the update route used to take it for a local script.
        self.assertRefused("POST", "/api/update", {"Origin": "null", "Content-Type": "text/plain"},
                           json.dumps({"action": "apply"}))
        updates.apply.assert_not_called()
        self.assertFalse(server._local_origin("null"))

    def test_a_page_whose_name_points_here_cannot_use_the_api(self):
        # DNS rebinding: the browser thinks it talks to the attacker's own site, so it sends that Host and no Origin.
        self.assertRefused("GET", "/api/alive", {"Host": f"rebind.attacker.example:{self.port}"})
        self.assertRefused("POST", "/api/cmd", {"Host": f"attacker.example:{self.port}",
                                                "Content-Type": "application/json"}, SKIP)
        page_bus.alive.assert_not_called()
        page_bus.send.assert_not_called()

    def test_a_cross_site_get_cannot_open_a_phantom_page_or_frame_the_player(self):
        # An <img> or no-cors fetch sends no Origin on a GET, only Sec-Fetch-Site.
        self.assertRefused("GET", "/api/cmd?pid=phantom", {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors",
                                                            "Sec-Fetch-Dest": "image"})
        self.assertRefused("GET", "/api/alive", {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors",
                                                    "Sec-Fetch-Dest": "empty"})
        self.assertRefused("GET", "/", {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                                        "Sec-Fetch-Dest": "iframe"})
        self.assertRefused("GET", "/api/cmd?pid=phantom", {"Sec-Fetch-Site": "cross-site",
                                                            "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})
        page_bus.poll_command.assert_not_called()


    def test_only_the_video_page_may_be_framed_and_only_by_this_machines_pages(self):
        frame = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/video?v=aaaaaaaaaaa", headers=dict(frame, Host=f"localhost:{self.port}"))
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Security-Policy"),
                         f"frame-ancestors http://127.0.0.1:{self.port} http://localhost:{self.port}")
        self.assertEqual(response.read(), server.VIDEO_PAGE.read_bytes())   # fixed: nothing from the request in it
        self.assertRefused("GET", "/video", dict(frame, Host=f"attacker.example:{self.port}"))
        self.assertRefused("GET", "/video", dict(frame, **{"Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}))
        self.assertRefused("GET", "/api/alive", frame)


class PlayerCallers(LocalApi):
    def test_the_page_sends_keys_likes_and_volume_from_its_own_address(self):
        for host in ("127.0.0.1", "localhost"):
            self.assertEqual(self.ask("POST", "/api/cmd", self.page(host), SKIP)[0], 200, host)
        self.assertEqual(self.ask("POST", "/api/rate", self.page(),
                                  json.dumps({"videoId": "x", "rating": "LIKE"}))[0], 200)
        self.assertEqual(self.ask("POST", "/api/volume", self.page(), json.dumps({"level": 40}))[0], 200)
        self.assertEqual(page_bus.send.call_count, 2)
        self.rate.assert_called_once()
        volume_events.set_volume.assert_called_once_with({"level": 40})

    def test_the_page_says_goodbye_with_a_beacon_and_polls_for_keys(self):
        beacon = dict(self.page(mode="no-cors"), **{"Content-Type": "text/plain;charset=UTF-8"})
        self.assertEqual(self.ask("POST", "/api/bye", beacon, json.dumps({"pid": "p1"}))[0], 200)
        page_bus.forget.assert_called_once_with("p1", {})
        poll = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
        self.assertEqual(self.ask("GET", "/api/cmd?pid=p1", poll)[0], 200)
        page_bus.poll_command.assert_called_once_with("p1", sounds=False)
        page_bus.sounding.assert_not_called()
        # Issue #108: a page whose music sounds says so in its poll, and a pressed update waits for the end of the track.
        self.assertEqual(self.ask("GET", "/api/cmd?pid=p1&playing=1", poll)[0], 200)
        page_bus.sounding.assert_called_once_with("p1")
        page_bus.poll_command.assert_called_with("p1", sounds=True)   # and takes the keys from a page that only polled (#521)
        self.assertEqual(page_bus.poll_command.call_count, 2)
        # A new page's first poll went out before its first track sounded: the track's start says so too.
        self.assertEqual(self.ask("POST", "/api/event", self.page(), json.dumps({"kind": "start", "pid": "p2"}))[0], 200)
        page_bus.sounding.assert_called_with("p2")
        player.on_event.assert_called_once()

    def test_the_page_opens_from_the_exe_the_address_bar_or_a_link(self):
        for site in ("none", "same-origin", "cross-site"):   # cross-site: a link to the player in the README
            status, html = self.ask("GET", "/?guest", {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "navigate",
                                                       "Sec-Fetch-Dest": "document"})
            self.assertEqual(status, 200, site)
            self.assertIn(b"<html", html[:2000].lower())
        self.assertEqual(self.ask("GET", "/")[0], 200)   # the exe's WebView2 and the Electron shell

    def test_the_exe_and_the_keys_send_no_origin(self):
        # keys.py and tests/exe/live.py use urllib, the exe's tray and title bar use WebClient: Host and nothing else.
        plain = {"Content-Type": "application/json"}
        self.assertEqual(self.ask("POST", "/api/cmd", plain, SKIP)[0], 200)
        page_bus.send.assert_called_once()
        self.assertEqual(page_bus.send.call_args.args[0], "next")
        status, text = self.ask("POST", "/api/update", plain, json.dumps({"action": "apply"}))
        self.assertEqual((status, json.loads(text)), (200, {"applied": True}))
        self.assertEqual(self.ask("GET", "/api/alive")[0], 200)
        for host in ("127.0.0.1", "localhost", "[::1]", "LOCALHOST"):
            self.assertEqual(self.ask("GET", "/api/alive", {"Host": f"{host}:{self.port}"})[0], 200, host)

    def test_the_retired_feedback_routes_are_gone(self):
        # #524: the page stopped asking for feedback notes in #193 and no exe or keys ever called them, so neither
        # GET nor POST /api/feedback is answered any more.
        self.assertEqual(self.ask("GET", "/api/feedback")[0], 404)
        self.assertEqual(self.ask("POST", "/api/feedback", self.page(), json.dumps({"tags": ["vocal"]}))[0], 404)
        self.assertFalse(hasattr(player, "on_feedback") or hasattr(player, "recent_feedback"))

    def test_a_dev_worker_on_another_port_and_the_default_port_both_count_as_the_page(self):
        # The Vite proxy rewrites Origin and Host to the worker it forwards to, which may run on any port.
        for port in (self.port, server.PORT):
            headers = dict(self.page(), Origin=f"http://127.0.0.1:{port}")
            self.assertEqual(self.ask("POST", "/api/cmd", headers, SKIP)[0], 200, port)


if __name__ == "__main__":
    unittest.main()
