"""The exe carries no Python packages (ADR-0005): desktop/windows/runtime_packages.py installs them from the lock.

Everything here is offline: the wheels are made in a temp folder and "PyPI" is a function.
"""
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.paths import ROOT

spec = importlib.util.spec_from_file_location("runtime_packages", ROOT / "desktop" / "windows" / "runtime_packages.py")
packages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packages)


def wheel(name, version, files, record=True):
    """The bytes of a wheel: its files, and a .dist-info with METADATA and (unless left out) RECORD."""
    info = f"{name}-{version}.dist-info"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        if record:    # a real wheel may list RECORD anywhere; the installer must still write it last
            archive.writestr(f"{info}/RECORD", "".join(f"{path},,\n" for path in files) + f"{info}/METADATA,,\n{info}/RECORD,,\n")
        for path, text in files.items():
            archive.writestr(path, text)
        archive.writestr(f"{info}/METADATA", f"Name: {name}\nVersion: {version}\n")
    return data.getvalue()


class Shop:
    """A stand-in for PyPI's file host: what each address serves, and what was asked for."""

    def __init__(self):
        self.files, self.asked = {}, []

    def add(self, name, version, data, served=None):
        url = f"https://files.pythonhosted.org/packages/aa/bb/{name}-{version}-py3-none-any.whl"
        self.files[url] = data if served is None else served
        return dict(name=name, version=version, url=url, sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    def open(self, request, timeout=None):
        self.asked.append(request.full_url)
        data = self.files[request.full_url]
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(data)


class Install(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.site = self.home / "python" / "Lib" / "site-packages"
        self.marker = self.home / "python" / ".runtime-lock"
        self.lock = self.home / "runtime-lock.json"
        self.shop = Shop()
        pause = mock.patch.object(packages.time, "sleep")
        pause.start()
        self.addCleanup(pause.stop)
        # Whatever a test feeds the installer, it must never write outside the test's own folder
        # (and the installer's own download folder in the system's temp).
        really_open = open
        def guarded(path, mode="r", *arguments, **options):
            target = Path(path).resolve()
            if "w" in mode and not (target.is_relative_to(self.home.resolve())
                                    or target.parent.name.startswith("adhd-wheels-")):
                raise AssertionError(f"the installer tried to write {path}")
            return really_open(path, mode, *arguments, **options)
        guard = mock.patch.object(packages, "open", guarded, create=True)
        guard.start()
        self.addCleanup(guard.stop)

    def write_lock(self, *entries):
        self.lock.write_text(json.dumps(dict(python=dict(version="3.11.9"), packages=list(entries))), encoding="utf-8")

    def sync(self, say=None):
        return packages.sync(self.lock, self.site, self.marker, opener=self.shop.open, say=say)

    def test_a_bare_python_gets_every_locked_package_and_the_shell_gets_its_marker(self):
        alpha = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha/__init__.py": "A = 1\n", "alpha/data/x.bin": "x"}))
        beta = self.shop.add("Beta_Pkg", "2.5", wheel("Beta_Pkg", "2.5", {"beta_pkg.py": "B = 2\n"}))
        self.write_lock(alpha, beta)
        said = []
        done = self.sync(said.append)
        self.assertEqual([item["name"] for item in done], ["alpha", "Beta_Pkg"])
        self.assertEqual((self.site / "alpha" / "__init__.py").read_text(), "A = 1\n")
        self.assertEqual((self.site / "beta_pkg.py").read_text(), "B = 2\n")
        self.assertEqual(self.marker.read_text(), hashlib.sha256(self.lock.read_bytes()).hexdigest())
        self.assertEqual(said[0], "step 0 2 0 alpha 1.0")
        self.assertEqual(said[-1], "step 2 2 100 done -")
        self.assertEqual({path.name for path in self.home.iterdir()}, {"python", "runtime-lock.json"})   # no downloads left

    def test_what_is_already_there_is_not_downloaded_again(self):
        alpha = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha.py": "A = 1\n"}))
        self.write_lock(alpha)
        self.sync()
        self.shop.asked.clear()
        self.marker.unlink()      # a player whose packages came inside an older exe has no marker
        self.assertEqual(self.sync(), [])
        self.assertEqual(self.shop.asked, [])
        self.assertTrue(self.marker.exists())

    def test_packages_that_pip_installed_under_another_spelling_count_as_installed(self):
        info = self.site / "yt_dlp-2026.8.19.dist-info"
        info.mkdir(parents=True)
        (info / "RECORD").write_text("yt_dlp/__init__.py,,\n../../bin/yt-dlp,,\n")
        entry = self.shop.add("yt-dlp", "2026.8.19", b"never asked for")
        self.write_lock(entry)
        self.assertEqual(self.sync(), [])
        self.assertEqual(self.shop.asked, [])

    def test_a_file_that_is_not_the_locked_one_is_refused_and_nothing_is_installed(self):
        good = wheel("alpha", "1.0", {"alpha.py": "A = 1\n"})
        evil = wheel("alpha", "1.0", {"alpha.py": "import os\n"})
        self.write_lock(self.shop.add("alpha", "1.0", good, served=evil))
        with self.assertRaises(packages.LockError):
            self.sync()
        self.assertFalse((self.site / "alpha.py").exists())
        self.assertFalse(self.marker.exists())
        self.assertEqual(len(self.shop.asked), 1, "a wrong file is not asked for again")

    def test_only_wheels_from_pypi_over_https_are_accepted(self):
        good = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha.py": ""}))
        for change in (dict(url="https://example.com/packages/alpha-1.0-py3-none-any.whl"),
                       dict(url=good["url"].replace("https://", "http://")),
                       dict(url=good["url"].replace(".whl", ".tar.gz")),
                       dict(url="https://files.pythonhosted.org.example.com/alpha-1.0-py3-none-any.whl"),
                       dict(sha256="unknown"), dict(version="")):
            self.write_lock(dict(good, **change))
            with self.assertRaises(packages.LockError):
                self.sync()
        self.assertEqual(self.shop.asked, [])
        self.assertFalse(self.site.exists())

    def test_a_lost_connection_is_tried_again_and_then_reported_without_a_marker(self):
        data = wheel("alpha", "1.0", {"alpha.py": "A = 1\n"})
        entry = self.shop.add("alpha", "1.0", data)
        self.write_lock(entry)
        answers = [ConnectionResetError("reset"), io.BytesIO(data)]
        def flaky(request, timeout=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        packages.sync(self.lock, self.site, self.marker, opener=flaky)
        self.assertTrue((self.site / "alpha.py").exists())
        self.marker.unlink()
        (self.site / "alpha-1.0.dist-info" / "RECORD").unlink()
        self.shop.files[entry["url"]] = TimeoutError("offline")
        with self.assertRaises(OSError):
            self.sync()
        self.assertEqual(len(self.shop.asked), packages.ATTEMPTS)
        self.assertFalse(self.marker.exists())

    def test_an_interrupted_installation_is_done_again(self):
        # RECORD is written last, so a package without it was cut off half way.
        entry = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha/__init__.py": "A = 1\n", "alpha/more.py": "M = 1\n"}))
        self.write_lock(entry)
        half = self.site / "alpha-1.0.dist-info"
        half.mkdir(parents=True)
        (half / "METADATA").write_text("Name: alpha\n")
        (self.site / "alpha").mkdir()
        (self.site / "alpha" / "__init__.py").write_text("half a fi")
        self.assertEqual(len(self.sync()), 1)
        self.assertEqual((self.site / "alpha" / "__init__.py").read_text(), "A = 1\n")
        self.assertTrue((self.site / "alpha" / "more.py").exists())

    def test_record_is_the_last_file_written(self):
        entry = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha.py": "A = 1\n", "zeta.py": "Z = 1\n"}))
        self.write_lock(entry)
        written = []
        opened = packages.open     # the guard of setUp stays in the chain
        def spy(path, mode="r", *arguments, **options):
            if "w" in mode and Path(path).is_relative_to(self.site):
                written.append(Path(path).relative_to(self.site).as_posix())
            return opened(path, mode, *arguments, **options)
        with mock.patch.object(packages, "open", spy):
            self.sync()
        self.assertEqual(written[-1], "alpha-1.0.dist-info/RECORD")
        self.assertEqual(set(written[:2]), {"alpha.py", "zeta.py"})

    def test_another_version_is_replaced_and_its_old_files_go(self):
        old = self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha/__init__.py": "A = 1\n", "alpha/gone.py": "", "alpha/sub/deep.py": ""}))
        other = self.shop.add("other", "3.0", wheel("other", "3.0", {"other.py": "O = 3\n"}))
        self.write_lock(old, other)
        self.sync()
        (self.site / "alpha" / "__pycache__").mkdir()
        (self.site / "alpha" / "__pycache__" / "gone.cpython-311.pyc").write_text("")
        new = self.shop.add("alpha", "2.0", wheel("alpha", "2.0", {"alpha/__init__.py": "A = 2\n"}))
        self.write_lock(new, other)
        self.shop.asked.clear()
        self.assertEqual([item["version"] for item in self.sync()], ["2.0"])
        self.assertEqual(self.shop.asked, [new["url"]])
        self.assertEqual((self.site / "alpha" / "__init__.py").read_text(), "A = 2\n")
        self.assertFalse((self.site / "alpha" / "gone.py").exists())
        self.assertFalse((self.site / "alpha" / "sub").exists())
        self.assertFalse((self.site / "alpha-1.0.dist-info").exists())
        self.assertEqual((self.site / "other.py").read_text(), "O = 3\n")

    def test_removing_a_package_never_leaves_site_packages(self):
        outside = self.home / "python" / "precious.txt"
        outside.parent.mkdir(parents=True)
        outside.write_text("keep")
        info = self.site / "alpha-1.0.dist-info"
        info.mkdir(parents=True)
        (self.site / "alpha.py").write_text("")
        (info / "RECORD").write_text(f"alpha.py,,\n../../precious.txt,,\n{outside},,\n..\\..\\precious.txt,,\n")
        packages.remove(self.site, info)
        self.assertEqual(outside.read_text(), "keep")
        self.assertFalse((self.site / "alpha.py").exists())
        self.assertTrue(self.site.exists())

    def test_a_wheel_cannot_write_outside_site_packages(self):
        for bad in ("../escape.py", "/abs/escape.py", "C:/escape.py", "alpha/../../escape.py"):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr(bad, "x")
                archive.writestr("alpha-1.0.dist-info/RECORD", "")
            self.write_lock(self.shop.add("alpha", "1.0", data.getvalue()))
            with self.assertRaises(packages.LockError):
                self.sync()
            self.assertFalse(list(self.home.rglob("escape.py")))
            self.assertFalse((self.site / "alpha-1.0.dist-info").exists(), "nothing is written before the wheel is checked")

    def test_the_data_folder_of_a_wheel_lands_where_pip_puts_it(self):
        files = {"alpha-1.0.data/purelib/alpha_pure.py": "P = 1\n", "alpha-1.0.data/platlib/alpha_plat.pyd": "binary",
                 "alpha-1.0.data/scripts/alpha-tool": "#!python\n", "alpha-1.0.data/headers/alpha.h": ""}
        self.write_lock(self.shop.add("alpha", "1.0", wheel("alpha", "1.0", files)))
        self.sync()
        self.assertEqual(sorted(path.name for path in self.site.iterdir()),
                         ["alpha-1.0.dist-info", "alpha_plat.pyd", "alpha_pure.py"])

    def test_a_zip_without_record_is_not_a_wheel(self):
        self.write_lock(self.shop.add("alpha", "1.0", wheel("alpha", "1.0", {"alpha.py": ""}, record=False)))
        with self.assertRaises(packages.LockError):
            self.sync()
        self.assertFalse(self.marker.exists())

    def test_the_command_reports_a_failure_in_one_line_and_a_nonzero_exit(self):
        self.write_lock(dict(name="alpha", version="1.0", url="https://example.com/alpha-1.0-py3-none-any.whl", sha256="0" * 64))
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = packages.main([str(self.lock), str(self.site), "--marker", str(self.marker)])
        self.assertEqual(code, 1)
        self.assertRegex(out.getvalue(), r"^error LockError: alpha: packages come only from https://files\.pythonhosted\.org\n$")


class TheLock(unittest.TestCase):
    """desktop/windows/runtime-lock.json is what a first launch downloads: it must be complete and exact."""

    LOCK = ROOT / "desktop" / "windows" / "runtime-lock.json"

    def test_the_lock_is_accepted_by_the_installer_and_covers_the_pinned_packages(self):
        lock = packages.read_lock(self.LOCK)
        locked = {packages.normal(item["name"]): item["version"] for item in lock["packages"]}
        pins = {}
        for line in (ROOT / "desktop" / "windows" / "exe" / "runtime-requirements.txt").read_text().splitlines():
            if "==" in line and not line.startswith("#"):
                name, version = line.split("==")
                pins[packages.normal(name)] = version.split(";")[0].strip()
        self.assertTrue(pins)
        for name, version in pins.items():
            self.assertEqual(locked.get(name), version, f"{name}: run python desktop/windows/exe/build.py --lock")
        self.assertEqual(len(locked), len(lock["packages"]), "one wheel per package")

    def test_every_wheel_runs_on_the_embedded_python_of_64_bit_windows(self):
        lock = json.loads(self.LOCK.read_text(encoding="utf-8"))
        minor = "cp3" + lock["python"]["version"].split(".")[1]
        for item in lock["packages"]:
            name = item["url"].rsplit("/", 1)[1]
            python, abi, platform = name[:-len(".whl")].split("-")[-3:]
            self.assertIn(platform, ("any", "win_amd64"), name)
            self.assertTrue(abi in ("none", "abi3", minor) and (minor in python.split(".") or abi in ("none", "abi3")), name)
            self.assertIsInstance(item["size"], int)
            self.assertIn(f"-{item['version']}-", name)

    def test_python_itself_comes_from_python_org_with_a_hash(self):
        python = json.loads(self.LOCK.read_text(encoding="utf-8"))["python"]
        self.assertEqual(python["url"], f"https://www.python.org/ftp/python/{python['version']}/python-{python['version']}-embed-amd64.zip")
        self.assertRegex(python["sha256"], r"^[0-9a-f]{64}$")
        self.assertGreater(python["size"], 5_000_000)


if __name__ == "__main__":
    unittest.main()
