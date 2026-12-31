"""M58 live UI: the version the page polls changes when player.html changes, and the page carries the swap host."""
import re
import time
import unittest
from unittest import mock

import server
from tests.paths import ROOT

HERE = ROOT


class LiveUi(unittest.TestCase):
    def setUp(self):   # an update test elsewhere may have left this process holding the page (#455)
        patch = mock.patch.dict(server.updates._page, held=False, snap=None)
        patch.start()
        self.addCleanup(patch.stop)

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

    def test_a_worker_update_holds_the_page_its_blocks_and_their_versions(self):
        tmp = HERE / "cache" / "live-ui-held"
        (tmp / "ui").mkdir(parents=True, exist_ok=True)
        (tmp / "app").mkdir(exist_ok=True)
        page, block, video = tmp / "player.html", tmp / "ui" / "one.js", tmp / "app" / "video.html"
        page.write_text("a"); block.write_text("a"); video.write_text("a")
        try:
            with mock.patch.object(server, "PAGE_FILE", page), mock.patch.object(server, "UI_DIR", tmp / "ui"), \
                    mock.patch.object(server, "APP_DIR", tmp / "app"):
                first = (server.ui_version(), server.ui_blocks())
                server.updates.hold_page(tmp)   # the old worker begins to write an update it will not run
                time.sleep(0.01)
                page.write_text("bb"); block.write_text("bb"); video.write_text("bb")
                self.assertEqual((server.ui_version(), server.ui_blocks()), first)   # the page does not swap
                sent = []
                handler = mock.Mock(path="/ui/one.js", server=mock.Mock(server_address=("127.0.0.1", 8791)))
                handler._send = lambda code, body, ctype="application/json", headers=(): sent.append((code, body))
                server.get_page(handler, {})
                server.Handler.do_GET(handler)
                handler.path = "/video"   # the card's video frame, which the held blocks talk to
                server.Handler.do_GET(handler)
                self.assertEqual(sent, [(200, b"a"), (200, b"a"), (200, b"a")])   # a reload or a new window too
                server.updates._page.update(held=False, snap=None)   # as the new worker answers
                newer = (server.ui_version(), server.ui_blocks())
                self.assertNotEqual(newer[0], first[0])
                self.assertNotEqual(newer[1], first[1])
                self.assertEqual(server.ui_block("one"), b"bb")
                self.assertEqual(server.app_file("video.html"), b"bb")
        finally:
            video.unlink(); block.unlink(); page.unlink(); (tmp / "app").rmdir(); (tmp / "ui").rmdir(); tmp.rmdir()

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

    def test_the_mock_worker_names_the_check_that_starts_it(self):
        """dev/live_ui_server.py stands in for the worker in a browser check of live editing. Its first line names that
        check, and the check exists, starts the server itself and asserts what it sees (issue #194)."""
        header = (HERE / "dev" / "live_ui_server.py").read_text(encoding="utf-8").splitlines()[0]
        users = re.findall(r"dev/[\w./-]+\.m?js\b", header)
        self.assertTrue(users, "the header names the check that uses this server")
        for name in users:
            with self.subTest(check=name):
                self.assertTrue((HERE / name).is_file(), name + " exists")
                code = (HERE / name).read_text(encoding="utf-8")
                self.assertRegex(code, r"spawn\([^)]*live_ui_server\.py", "the check starts the mock worker itself")
                self.assertRegex(code, r"\bassert\b", "the check asserts what it sees")

    def test_blocks_are_listed_and_served(self):
        """ui/<name>.js is a block: the page asks for the versions, loads each file and loads it again on a change."""
        import io
        versions = server.ui_blocks()
        self.assertIn("algo-panel", versions)
        tmp = HERE / "cache" / "ui-blocks-test"
        tmp.mkdir(parents=True, exist_ok=True)
        (tmp / "one.js").write_text("export function mount(){ return {} }")
        with mock.patch.object(server, "UI_DIR", tmp):
            first = server.ui_blocks()
            self.assertEqual(list(first), ["one"])
            time.sleep(0.01)
            (tmp / "one.js").write_text("export function mount(){ return {render(){}} }")
            self.assertNotEqual(first, server.ui_blocks())
            sent = []
            handler = mock.Mock(path="/ui/one.js")
            handler._send = lambda code, body, ctype="application/json": sent.append((code, ctype, body))
            server.Handler.do_GET(handler)
            self.assertEqual(sent[0][:2], (200, "text/javascript"))
            for outside in ("/ui/../server.py", "/ui/missing.js", "/ui/One.JS"):
                sent.clear(); handler.path = outside
                server.Handler.do_GET(handler)
                self.assertEqual(sent[0][0], 404, outside)
        (tmp / "one.js").unlink(); tmp.rmdir()

    def test_page_mounts_blocks_and_hands_their_state_over(self):
        html = (HERE / "player.html").read_text(encoding="utf-8")
        self.assertIn("'/ui/'+name+'.js?v='", html)
        self.assertIn("blocks:Object.fromEntries", html)
        self.assertNotIn("function algoContributions", html)   # the panel's code lives in ui/algo-panel.js
        hosts = html[html.index("const BLOCK_HOSTS={"):html.index("const blocks={}")]
        for path in sorted((HERE / "ui").glob("*.js")):   # every block file is mounted by the page, and the reverse
            self.assertIn("export function mount(host", path.read_text(encoding="utf-8"), path.name)
            self.assertIn(f"'{path.stem}':()=>", hosts)
        self.assertEqual(hosts.count("':()=>"), len(list((HERE / "ui").glob("*.js"))))


if __name__ == "__main__":
    unittest.main()
