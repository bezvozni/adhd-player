"""M58 live UI: the version the page polls changes when player.html changes, and the page carries the swap host."""
import time
import unittest
from unittest import mock

import server
from tests.paths import ROOT

HERE = ROOT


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

    def test_vite_dev_server_can_still_patch_the_host(self):
        """dev/vite pushes changes through two small edits of the live host; they must still find their place."""
        html = (HERE / "player.html").read_text(encoding="utf-8")
        plugin = (HERE / "dev" / "vite" / "live-player.mjs").read_text(encoding="utf-8")
        for anchor in ("async function check(){", "    nativeTimeout(check,1000);\n  }"):
            self.assertIn(repr(anchor)[1:-1], plugin)
            self.assertEqual(html.count(anchor), 1)


if __name__ == "__main__":
    unittest.main()
