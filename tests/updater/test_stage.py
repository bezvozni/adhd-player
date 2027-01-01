"""Download and stage an update ahead of its moment: updater/source.py and updater/stage.py (#330 step 11, #417).

Offline: GitHub is a stand-in HTTP server on 127.0.0.1 (ADHD_UPDATE_API), the archives are built here, and every
folder is a temporary one, never the checkout's cache.
"""

import errno
import hashlib
import io
import json
import shutil
import tempfile
import threading
import types
import unittest
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from updater import source, stage

SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
HOST = '<!doctype html>\n<script id="live-host">\n/* host */\n</script>\n<body>{}</body>'
BASE = {"music.py": "print('music')\n", "updates.py": "X = 1\n", "server.py": "Y = 2\n",
        "player.html": HOST.format("page"), "ui/card.js": "card()\n", "README.md": "# read me\n"}


def zipball(files=None, sha=SHA, top=None, method=zipfile.ZIP_DEFLATED, extra=()):
    files = dict(BASE if files is None else files)
    top = top or f"bezvozni-adhd-player-{sha[:7]}"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as archive:
        archive.writestr(top + "/", "")
        for path, text in files.items():
            archive.writestr(f"{top}/{path}", text)
        for name, text in extra:
            archive.writestr(name, text)
    return out.getvalue()


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Folder(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="stage-")) / "player"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root.parent, ignore_errors=True)

    def put(self, files):
        for path, text in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

    def stage_folder(self):
        return self.root / "cache" / "update" / "stage"


class ApiBase(unittest.TestCase):
    def test_github_by_default(self):
        self.assertEqual(source.api_base({}), "https://api.github.com")

    def test_a_stand_in_only_on_127_0_0_1_over_plain_http(self):
        self.assertEqual(source.api_base({"ADHD_UPDATE_API": "http://127.0.0.1:8123/"}), "http://127.0.0.1:8123")
        for value in ("https://evil.example", "http://localhost:8123", "http://127.0.0.1.evil.example",
                      "http://user:pw@127.0.0.1:8123", "https://127.0.0.1:8123", "ftp://127.0.0.1"):
            self.assertEqual(source.api_base({"ADHD_UPDATE_API": value}), "https://api.github.com", value)


class TokenLookup(Folder):
    def test_beside_the_folder_first_then_state(self):
        self.assertIsNone(source.token_file(self.root))
        self.assertEqual(source.read_token(self.root), "")
        self.put({"state/github-token.txt": "inner\n"})
        self.assertEqual(source.read_token(self.root), "inner")
        (self.root.parent / "github-token.txt").write_text("\ufeffouter\n", encoding="utf-8")
        self.assertEqual(source.read_token(self.root), "outer")

    def test_an_empty_file_is_no_token(self):
        (self.root.parent / "github-token.txt").write_text("  \n", encoding="utf-8")
        self.assertIsNone(source.token_file(self.root))


class StandIn(BaseHTTPRequestHandler):
    seen = []
    head = {"sha": SHA, "commit": {"message": "Newest change\n\nbody"}}
    archive = b""

    def do_GET(self):
        StandIn.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/repos/bezvozni/adhd-player/commits/main":
            body, kind = json.dumps(StandIn.head).encode(), "application/json"
        elif self.path == f"/repos/bezvozni/adhd-player/zipball/{SHA}":
            body, kind = StandIn.archive, "application/zip"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Redirect(BaseHTTPRequestHandler):
    to = ""
    seen = []

    def do_GET(self):
        if Redirect.to and self.path.startswith("/repos/"):
            self.send_response(302)
            self.send_header("Location", Redirect.to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        Redirect.seen.append(self.headers.get("Authorization"))
        body = json.dumps({"sha": SHA, "commit": {"message": "m"}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Source(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = source.api_base({"ADHD_UPDATE_API": f"http://127.0.0.1:{cls.server.server_port}"})

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        StandIn.seen = []
        StandIn.head = {"sha": SHA, "commit": {"message": "Newest change\n\nbody"}}

    def test_the_newest_commit_with_the_token(self):
        self.assertEqual(source.latest("tok", self.base), (SHA, "Newest change"))
        self.assertEqual(StandIn.seen, [("/repos/bezvozni/adhd-player/commits/main", "Bearer tok")])

    def test_anonymously_without_a_token(self):
        source.latest("", self.base)
        self.assertEqual(StandIn.seen[-1][1], None)

    def test_an_answer_without_a_commit_is_refused(self):
        StandIn.head = {"sha": "abc"}
        with self.assertRaises(ValueError):
            source.latest("", self.base)

    def test_the_zipball_of_exactly_that_commit(self):
        StandIn.archive = zipball()
        self.assertEqual(source.zipball(SHA, "tok", self.base), StandIn.archive)
        with self.assertRaises(ValueError):
            source.zipball(SHA[:7], "tok", self.base)

    def serve(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_a_redirect_to_another_host_goes_without_the_token(self):
        first, other = self.serve(), self.serve()
        Redirect.seen = []
        self.addCleanup(setattr, Redirect, "to", "")
        Redirect.to = f"http://localhost:{other}/elsewhere"      # another host name
        source.latest("SECRET", f"http://127.0.0.1:{first}")
        Redirect.to = f"http://127.0.0.1:{first}/same-origin"    # the same scheme, host and port keep it
        source.latest("SECRET", f"http://127.0.0.1:{first}")
        self.assertEqual(Redirect.seen, [None, "Bearer SECRET"])

    def test_every_redirect_code_drops_the_token_off_its_origin(self):
        handler = source.TokenStaysHome()
        for code in (301, 302, 303, 307, 308):
            for start, target, kept in (("https://api.github.com/x", "https://api.github.com/y", True),
                                        ("https://api.github.com/x", "https://codeload.github.com/y", False),
                                        ("https://api.github.com/x", "http://api.github.com/y", False),
                                        ("https://api.github.com/x", "https://api.github.com:8443/y", False),
                                        ("https://api.github.com/x", "https://API.github.com:443/y", True)):
                request = urllib.request.Request(start, headers={"Authorization": "Bearer SECRET"})
                new = handler.redirect_request(request, None, code, "moved", {}, target)
                self.assertEqual(new.has_header("Authorization"), kept, (code, target))

    def test_an_answer_that_is_not_a_commit_is_refused(self):
        for head in ({"sha": SHA + "0"}, [SHA], "text"):
            with self.subTest(head=head):
                StandIn.head = head
                with self.assertRaises(ValueError):
                    source.latest("", self.base)

    def test_a_stand_in_elsewhere_is_never_used(self):
        self.assertEqual(source.api_base({"ADHD_UPDATE_API": "http://example.com"}), source.API)


class Stage(Folder):
    def test_a_sound_commit_is_staged_with_its_manifest_last(self):
        folder = stage.stage(zipball(), SHA, self.root)
        self.assertEqual(folder, self.stage_folder() / SHA)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sha"], SHA)
        self.assertEqual(manifest["root"], str(self.root))
        self.assertEqual(manifest["files"], {path: sha256(text) for path, text in BASE.items()})
        self.assertEqual((folder / "files" / "ui" / "card.js").read_text(encoding="utf-8"), "card()\n")
        self.assertEqual(stage.staged(self.root, SHA), folder)
        self.assertFalse((self.stage_folder() / (SHA + ".partial")).exists())

    def test_only_a_full_sha_names_a_stage(self):
        for sha in ("0123456/../../../escaped", SHA[:7], SHA.upper(), "../" + SHA, None):
            with self.assertRaises(stage.StageError, msg=sha):
                stage.stage(zipball(top="bezvozni-adhd-player-0123456"), sha, self.root)
            with self.assertRaises(stage.StageError, msg=sha):
                stage.staged(self.root, sha)
        self.assertFalse((self.root / "cache").exists() and any((self.root / "cache").rglob("*")))

    def test_a_finished_stage_is_kept(self):
        folder = stage.stage(zipball(), SHA, self.root)
        self.assertEqual(stage.stage(b"not even a zip", SHA, self.root), folder)

    def test_a_stage_whose_manifest_names_another_commit_does_not_count(self):
        folder = self.stage_folder() / SHA
        (folder / "files").mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"sha": OTHER, "files": {}}), encoding="utf-8")
        self.assertIsNone(stage.staged(self.root, SHA))
        stage.stage(zipball(), SHA, self.root)
        self.assertEqual(stage.read_manifest(folder)["sha"], SHA)

    def test_a_new_stage_removes_the_old_ones(self):
        stage.stage(zipball(sha=OTHER), OTHER, self.root)
        stage.stage(zipball(), SHA, self.root)
        self.assertEqual(sorted(p.name for p in self.stage_folder().iterdir()), [SHA])

    def test_keep_paths_are_not_staged(self):
        folder = stage.stage(zipball(dict(BASE, **{"cache/x.txt": "x", "state/s.json": "{}", "State/t.json": "{}"})),
                             SHA, self.root)
        self.assertEqual(sorted(stage.read_manifest(folder)["files"]), sorted(BASE))
        self.assertFalse((folder / "files" / "cache").exists())

    def refused(self, data, sha=SHA, words=""):
        with self.assertRaises(stage.StageError) as caught:
            stage.stage(data, sha, self.root)
        self.assertIn(words, str(caught.exception))
        self.assertFalse(self.stage_folder().exists() and any(self.stage_folder().iterdir()))
        return caught.exception

    def test_a_damaged_member_is_refused(self):
        data = bytearray(zipball(dict(BASE, **{"big.py": "VALUE = 'abcdefghijklmnop'\n"}), method=zipfile.ZIP_STORED))
        at = bytes(data).index(b"abcdefghijklmnop")
        data[at] ^= 1
        self.refused(bytes(data), words="damaged")

    def test_not_a_zip(self):
        self.refused(b"<html>rate limited</html>", words="zip")

    def test_one_top_folder_named_after_the_commit(self):
        self.refused(zipball(top="bezvozni-adhd-player-fedcba9"), words="not of commit")
        self.refused(zipball(top="bezvozni-adhd-player-012"), words="not of commit")
        self.refused(zipball(extra=[("second/x.py", "x")]), words="one top folder")

    def test_a_path_the_swap_would_refuse(self):
        self.refused(zipball(extra=[(f"bezvozni-adhd-player-{SHA[:7]}/ui/../../x.py", "x")]), words="refuse")

    def test_two_names_for_one_file_on_windows(self):
        self.refused(zipball(dict(BASE, **{"ui/Card.js": "other()\n"})), words="one file")

    def test_a_name_that_is_a_file_and_a_folder(self):
        self.refused(zipball(dict(BASE, **{"ui/card.js/x.js": "x\n"})), words="file and a folder")
        self.refused(zipball(dict(BASE, **{"UI/card.js/x.js": "x\n"})), words="file and a folder")
        self.refused(zipball(dict(BASE, **{"music.py/x.js": "x\n"})), words="file and a folder")

    def test_an_unreadable_member_is_a_bad_archive(self):
        original = zipfile.ZipFile.testzip
        self.addCleanup(setattr, zipfile.ZipFile, "testzip", original)

        def unsupported(archive):
            raise NotImplementedError("That compression method is not supported")
        zipfile.ZipFile.testzip = unsupported
        self.refused(zipball(), words="unreadable")

    def test_the_files_a_worker_needs(self):
        for name in ("music.py", "updates.py", "server.py", "player.html"):
            files = dict(BASE)
            del files[name]
            self.refused(zipball(files), words=name)

    def test_a_stale_partial_is_cleared_first(self):
        junk = self.stage_folder() / (SHA + ".partial") / "files" / "junk.py"
        junk.parent.mkdir(parents=True)
        junk.write_text("left from a cut-off stage\n", encoding="utf-8")
        folder = stage.stage(zipball(), SHA, self.root)
        self.assertFalse((folder / "files" / "junk.py").exists())

    def test_worker_code_must_compile(self):
        self.refused(zipball(dict(BASE, **{"volume/flow.py": "def broken(:\n"})), words="volume/flow.py")

    def test_a_broken_test_or_experiment_does_not_block(self):
        stage.stage(zipball(dict(BASE, **{"tests/x/test_a.py": "def (:\n", "experiments/a/b.py": "(("})), SHA,
                    self.root)

    def test_too_little_space_is_refused_before_writing(self):
        need = 2 * sum(len(text.encode("utf-8")) for text in BASE.values()) + stage.SPACE_MARGIN
        with self.assertRaises(stage.NoSpace):
            stage.stage(zipball(), SHA, self.root, disk_usage=lambda path: types.SimpleNamespace(free=need - 1))
        self.assertEqual(list(self.stage_folder().iterdir()), [])
        stage.stage(zipball(), SHA, self.root, disk_usage=lambda path: types.SimpleNamespace(free=need))
        self.assertIsNotNone(stage.staged(self.root, SHA))

    def test_a_disk_that_fills_up_leaves_nothing(self):
        calls = []

        def write(path, data):
            calls.append(path)
            if len(calls) == 3:
                raise OSError(errno.ENOSPC, "No space left on device")
            stage._write(path, data)

        with self.assertRaises(stage.NoSpace):
            stage.stage(zipball(), SHA, self.root, write=write)
        self.assertEqual(list(self.stage_folder().iterdir()), [])
        self.assertIsNone(stage.staged(self.root, SHA))

    def test_another_write_error_is_raised_and_leaves_nothing(self):
        def write(path, data):
            raise PermissionError(errno.EACCES, "denied")

        with self.assertRaises(PermissionError):
            stage.stage(zipball(), SHA, self.root, write=write)
        self.assertEqual(list(self.stage_folder().iterdir()), [])

    def test_an_old_stage_survives_a_failed_new_one(self):
        stage.stage(zipball(sha=OTHER), OTHER, self.root)
        with self.assertRaises(stage.StageError):
            stage.stage(zipball(dict(BASE, **{"music.py": "def (:"})), SHA, self.root)
        self.assertIsNotNone(stage.staged(self.root, OTHER))


class Plan(Folder):
    def test_only_changed_bytes_and_their_classes(self):
        self.put(BASE)
        folder = stage.stage(zipball(dict(BASE, **{"ui/card.js": "card(2)\n", "README.md": "# new\n"})), SHA, self.root)
        self.assertEqual(stage.plan(folder, self.root),
                         {"sha": SHA, "writes": ["README.md", "ui/card.js"], "deletes": [], "classes": ["page"],
                          "host": False})

    def test_a_first_update_writes_everything_it_lacks(self):
        folder = stage.stage(zipball(), SHA, self.root)
        result = stage.plan(folder, self.root)
        self.assertEqual(result["writes"], sorted(BASE))
        # no page on disk to compare with counts as another live host: the reload waits for a pause, the safe way
        self.assertEqual(result["classes"], ["host", "page", "worker"])

    def test_only_what_the_previous_update_brought_is_deleted(self):
        self.put(dict(BASE, **{"old.py": "gone\n", "mine.py": "the listener's\n"}))
        (self.root / ".source-manifest").write_text(json.dumps({"files": sorted(BASE) + ["old.py"]}), encoding="utf-8")
        folder = stage.stage(zipball(), SHA, self.root)
        result = stage.plan(folder, self.root)
        self.assertEqual((result["writes"], result["deletes"], result["classes"]), ([], ["old.py"], ["worker"]))

    def test_a_file_the_previous_update_brought_that_is_already_gone(self):
        self.put(BASE)
        (self.root / ".source-manifest").write_text(json.dumps({"files": sorted(BASE) + ["gone.py"]}), encoding="utf-8")
        folder = stage.stage(zipball(), SHA, self.root)
        self.assertEqual((stage.plan(folder, self.root)["deletes"], stage.plan(folder, self.root)["classes"]), ([], []))

    def test_a_live_host_change_is_its_own_class(self):
        self.put(BASE)
        folder = stage.stage(zipball(dict(BASE, **{"player.html": HOST.replace("/* host */", "/* host 2 */")})), SHA,
                             self.root)
        result = stage.plan(folder, self.root)
        self.assertEqual((result["classes"], result["host"]), (["host"], True))

    def test_a_page_change_outside_the_host_is_a_page_change(self):
        self.put(BASE)
        folder = stage.stage(zipball(dict(BASE, **{"player.html": HOST.format("other page")})), SHA, self.root)
        self.assertEqual(stage.plan(folder, self.root)["classes"], ["page"])

    def test_an_unfinished_stage_has_no_plan(self):
        with self.assertRaises(stage.StageError):
            stage.plan(self.stage_folder() / SHA, self.root)

    def test_a_broken_manifest_counts_as_none(self):
        (self.root / ".source-manifest").write_text("not json", encoding="utf-8")
        self.assertEqual(stage.previous_manifest(self.root), set())


class Wheels(Folder):
    def packages(self, wanted, downloads):
        def download(package, folder, opener=None):
            downloads.append(package["name"])
            target = Path(folder) / package["url"].rsplit("/", 1)[-1]
            target.write_bytes(package["name"].encode())
            return target
        return types.SimpleNamespace(read_lock=lambda path: {"packages": wanted},
                                     missing=lambda lock, site: lock["packages"], download=download)

    def staged_with_lock(self):
        return stage.stage(zipball(dict(BASE, **{stage.LOCK: '{"packages": []}'})), SHA, self.root)

    def test_the_missing_wheels_are_fetched_and_a_good_one_is_reused(self):
        (self.root / "runtime" / "python" / "Lib" / "site-packages").mkdir(parents=True)
        wheels = self.root / "cache" / "update" / "wheels"
        wheels.mkdir(parents=True)
        (wheels / "b-1-py3-none-any.whl").write_bytes(b"b")
        (wheels / "c-1-py3-none-any.whl").write_bytes(b"a broken download")
        wanted = [{"name": name, "url": f"https://files.pythonhosted.org/{name}-1-py3-none-any.whl",
                   "sha256": hashlib.sha256(name.encode()).hexdigest()} for name in "abc"]
        downloads = []
        got = stage.prefetch_wheels(self.staged_with_lock(), self.root, packages=self.packages(wanted, downloads))
        self.assertEqual(downloads, ["a", "c"])   # b is cached and sound; c is cached but not the locked file
        self.assertEqual(sorted(p.name for p in got),
                         ["a-1-py3-none-any.whl", "b-1-py3-none-any.whl", "c-1-py3-none-any.whl"])

    def test_a_checkout_without_the_exe_python_fetches_nothing(self):
        downloads = []
        got = stage.prefetch_wheels(self.staged_with_lock(), self.root, packages=self.packages([{}], downloads))
        self.assertEqual((got, downloads), ([], []))

    def test_no_lock_in_the_stage_fetches_nothing(self):
        (self.root / "runtime" / "python" / "Lib" / "site-packages").mkdir(parents=True)
        downloads = []
        folder = stage.stage(zipball(), SHA, self.root)
        self.assertEqual(stage.prefetch_wheels(folder, self.root, packages=self.packages([{}], downloads)), [])

    def test_the_real_installer_reads_the_real_lock(self):
        from tests.paths import ROOT
        packages = stage._packages(ROOT)
        lock = packages.read_lock(ROOT / stage.LOCK)
        self.assertTrue(lock["packages"])
        self.assertTrue(callable(packages.download) and callable(packages.missing))


if __name__ == "__main__":
    unittest.main()
