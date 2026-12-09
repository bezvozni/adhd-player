"""M58 live UI: the version the page polls changes when player.html changes, and the page carries the swap host."""
import os
import time
import unittest
from pathlib import Path
from unittest import mock

os.makedirs(Path(__file__).with_name("cache"), exist_ok=True)
import server  # noqa: E402

HERE = Path(__file__).resolve().parent


class LiveUi(unittest.TestCase):
    def test_version_follows_the_page_file(self):
        tmp = HERE / "cache" / "live-ui-test.html"
        tmp.write_text("a")
        with mock.patch.object(server, "PAGE_FILE", str(tmp)):
            first = server.ui_version()
            time.sleep(0.01)
            tmp.write_text("bb")
            self.assertNotEqual(first, server.ui_version())
        tmp.unlink()
        with mock.patch.object(server, "PAGE_FILE", str(tmp)):
            self.assertEqual(server.ui_version(), "")

    def test_page_has_the_host_before_the_page_code(self):
        html = (HERE / "player.html").read_text(encoding="utf-8")
        self.assertLess(html.index('<script id="live-host">'), html.index("<script>\nconst APP_NAME"))
        self.assertIn("LIVE.handover=", html)
        self.assertIn("/api/ui-version", html)


if __name__ == "__main__":
    unittest.main()
