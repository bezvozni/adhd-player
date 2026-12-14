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
