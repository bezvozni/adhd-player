import json, os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import accounts


class SavedSignIn(unittest.TestCase):
    """The exe's own sign-in window (state/accounts/cookies.json) works on a PC without Firefox."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.file = Path(self.dir.name) / "cookies.json"
        patch = mock.patch.object(accounts, "SAVED", str(self.file))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.dir.cleanup)

    def write(self, rows):
        self.file.write_text(json.dumps(rows), encoding="utf-8")

    def test_saved_cookies_win_over_firefox(self):
        self.write([{"domain": ".youtube.com", "name": "SAPISID", "value": "own"}])
        fx = [SimpleNamespace(domain=".youtube.com", name="SAPISID", value="firefox")]
        with mock.patch.object(accounts, "firefox", return_value=fx):
            self.assertEqual([c.value for c in accounts.jar("youtube.com")], ["own"])

    def test_firefox_when_nothing_saved_for_the_site(self):
        self.write([{"domain": ".google.com", "name": "SID", "value": "g"}])
        fx = [SimpleNamespace(domain=".youtube.com", name="SAPISID", value="firefox")]
        with mock.patch.object(accounts, "firefox", return_value=fx):
            self.assertEqual([c.value for c in accounts.jar("youtube.com")], ["firefox"])

    def test_status_without_firefox_profile(self):
        self.write([{"domain": ".youtube.com", "name": "SAPISID", "value": "own"}])
        with mock.patch.object(accounts, "PROFILE", os.path.join(self.dir.name, "missing")):
            state = accounts.status()
        self.assertTrue(state["youtube_music"])
        self.assertFalse(state["spotify"])

    def test_broken_file_is_ignored(self):
        self.file.write_text("{not json", encoding="utf-8")
        self.assertEqual(accounts.saved(), [])


class TrayLoad(unittest.TestCase):
    def test_account_states_carry_the_players_load(self):
        from unittest.mock import patch
        import server
        with patch.object(server.resource_usage, "snapshot", return_value={"cpu_percent": 12.4, "cpu_peak": 25.0,
                                                                           "ram_mib": 812}):
            s = server.account_states()
        self.assertEqual((s["cpu"], s["cpu_peak"], s["ram_mib"]), (12, 25, 812))
        with patch.object(server.resource_usage, "snapshot", return_value=None):
            self.assertIsNone(server.account_states()["cpu"])

    def test_the_exe_names_itself_on_its_poll(self):
        # #253: Accounts.cs polls "api/accounts?exe=<pid>&webview=<exe folder>\\player"; the route hands both on, so
        # the load counts the exe and its window. An older exe polls with no query and changes nothing.
        from unittest.mock import patch
        import server
        with patch.object(server.resource_usage, "exe_reported") as reported, \
             patch.object(server.resource_usage, "snapshot", return_value=None):
            server.GET_ROUTES["/api/accounts"](SimpleNamespace(_json=lambda value: value), {})
            reported.assert_not_called()
            query = {"exe": ["4321"], "webview": ["D:\\Apps\\ADHD\\player"]}
            answer = server.GET_ROUTES["/api/accounts"](SimpleNamespace(_json=lambda value: value), query)
            reported.assert_called_once_with("4321", "D:\\Apps\\ADHD\\player")
            self.assertIn("cpu", answer)
            server.account_states({"exe": ["4321"]})
            reported.assert_called_with("4321", "")


if __name__ == "__main__":
    unittest.main()
