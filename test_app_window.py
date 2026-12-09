"""The player installs as its own app window (PWA) and opens without a browser tab."""
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import urllib.request

import desktop
import server

ROOT = Path(__file__).resolve().parent


class AppWindowTests(unittest.TestCase):
    def test_manifest_is_installable_standalone_with_large_icons(self):
        manifest = json.loads((ROOT / "app" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/")
        sizes = {i["sizes"] for i in manifest["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon in manifest["icons"]:
            self.assertIn(icon["src"][len("/app/"):], server.APP_FILES)
        self.assertIn('<link rel="manifest" href="/app/manifest.webmanifest">',
                      (ROOT / "player.html").read_text(encoding="utf-8"))

    def test_server_serves_app_files_uncached_and_nothing_else_from_app(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            for name, ctype in server.APP_FILES.items():
                with urllib.request.urlopen(f"{base}/app/{name}") as r:
                    self.assertEqual(r.read(), (ROOT / "app" / name).read_bytes())
                    self.assertTrue(r.headers["Content-Type"].startswith(ctype))
                    self.assertEqual(r.headers["Cache-Control"], "no-store")
            with self.assertRaises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(f"{base}/app/../player.py")
            self.assertEqual(missing.exception.code, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_player_opens_as_app_window_with_its_own_profile_and_sound_allowed(self):
        args = desktop.app_window_args("chrome", desktop.PLAYER_URL, "D:/music/browser/chrome-player")
        self.assertIn("--app=" + desktop.PLAYER_URL, args)
        self.assertIn("--user-data-dir=D:/music/browser/chrome-player", args)
        self.assertIn("--autoplay-policy=no-user-gesture-required", args)

    def test_windows_backend_falls_back_to_the_default_browser_without_chrome(self):
        from desktop import windows
        with (patch.object(windows, "chrome_path", return_value="Z:/missing/chrome.exe"),
              patch.object(windows.os, "startfile", create=True) as startfile,
              patch.object(windows.subprocess, "Popen") as run):
            windows.open_player(desktop.PLAYER_URL)
        run.assert_not_called()
        startfile.assert_called_once_with(desktop.PLAYER_URL)


if __name__ == "__main__":
    unittest.main()
