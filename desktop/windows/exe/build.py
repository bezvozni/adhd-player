"""Build ADHDPlayer.exe (M58) on Windows: one executable that unpacks the player beside itself on first launch.

    python desktop/windows/exe/build.py            # -> desktop/windows/exe/dist/ADHDPlayer.exe
    python desktop/windows/exe/build.py --lock     # rewrite desktop/windows/runtime-lock.json (any OS, needs pip)

Needs only Windows (the .NET Framework csc.exe that ships with it) and any Python to run this file; without Visual
Studio's C compiler the exe has no helper for the keys over administrator windows (admin_keys_helper). The WebView2 SDK
(the window; the WebView2 runtime itself is part of Windows 10/11) is downloaded into desktop/windows/exe/vendor/
(git-ignored) at a pinned version.

The payload is every tracked file of the checkout except CI and this build folder, plus the WebView2 loader.
No program is in it:
  - Python and its packages (docs/adr/0005): the shell downloads the official embeddable Python and the packages on
    the first start (Runtime.cs, desktop/windows/runtime_packages.py). What exactly, with SHA-256, is in
    desktop/windows/runtime-lock.json, which --lock writes from runtime-requirements.txt.
  - ffmpeg (docs/adr/0002): the worker uses the system one or installs one itself (ffmpeg_tool.py).
  - rclone (docs/adr/0003): the Google Drive sign-in is the player's own code (drive_audio.py).
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
VENDOR = HERE / "vendor"
DIST = HERE / "dist"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

LOCK = HERE.parent / "runtime-lock.json"   # in the payload: the shell and runtime_packages.py read it
REQUIREMENTS = HERE / "runtime-requirements.txt"

PYTHON = "3.11.9"   # last 3.11 release with a Windows embeddable zip; the checkout's runtime is 3.11 too
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip"
# Seen identical from python.org on the CI runner and on an independent mirror's listing (2026-12-14).
PYTHON_SHA256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"
PYTHON_SIZE = 11249023
WEBVIEW = "1.0.2792.45"
WEBVIEW_URL = f"https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/{WEBVIEW}"

# Never in the payload: CI, the tests, this build, the Electron prototype and anything private (those are git-ignored anyway).
SKIP_PREFIXES = (".github/", "tests/", "desktop/windows/exe/", "desktop/main.js", "desktop/backend.js", "desktop/test-backend.js",
                 "desktop/package.json")


def fetch(url, name):
    dest = VENDOR / "downloads" / name
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print("download", url, flush=True)
        tmp = dest.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=300) as response, open(tmp, "wb") as out:
            shutil.copyfileobj(response, out)
        tmp.replace(dest)
    print(f"  {name}: {dest.stat().st_size // 1024} KB sha256 {hashlib.sha256(dest.read_bytes()).hexdigest()}")
    return dest


def lock():
    """Rewrite runtime-lock.json: the embeddable Python and every wheel the pinned packages need on 64-bit Windows
    (their own requirements included), each with its PyPI address, size and SHA-256. pip only resolves here;
    nothing is installed."""
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder, "report.json")
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--dry-run",
                        "--ignore-installed", "--only-binary=:all:", "--platform", "win_amd64",
                        "--python-version", PYTHON.rsplit(".", 1)[0], "--implementation", "cp",
                        "--target", str(Path(folder, "site")), "--report", str(report), "-r", str(REQUIREMENTS)],
                       check=True)
        resolved = json.loads(report.read_text(encoding="utf-8"))["install"]
    packages = []
    for item in resolved:
        name, version = item["metadata"]["name"], item["metadata"]["version"]
        url, sha = item["download_info"]["url"], item["download_info"]["archive_info"]["hashes"]["sha256"]
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as response:
            files = json.load(response)["urls"]
        size = next(entry["size"] for entry in files if entry["digests"]["sha256"] == sha)
        packages.append(dict(name=name, version=version, url=url, sha256=sha, size=size))
    packages.sort(key=lambda package: package["name"].lower())
    content = dict(python=dict(version=PYTHON, url=PYTHON_URL, sha256=PYTHON_SHA256, size=PYTHON_SIZE),
                   packages=packages)
    LOCK.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    total = sum(package["size"] for package in packages)
    print(f"{LOCK}: Python {PYTHON} and {len(packages)} packages, {(PYTHON_SIZE + total) / 2**20:.1f} MB to download")
    return LOCK


def webview():
    target = VENDOR / f"webview2-{WEBVIEW}"
    if not (target / "build").exists():
        with zipfile.ZipFile(fetch(WEBVIEW_URL, f"webview2.{WEBVIEW}.nupkg")) as archive:
            archive.extractall(target)
    lib = target / "lib" / "net462"
    return lib / "Microsoft.Web.WebView2.Core.dll", lib / "Microsoft.Web.WebView2.WinForms.dll", \
        target / "build" / "native" / "x64" / "WebView2Loader.dll"


def tracked_files():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8").split("\0")
    return [n for n in names if n and not n.startswith(SKIP_PREFIXES) and (ROOT / n).is_file()]


def payload(dest, loader):
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in tracked_files():
            archive.write(ROOT / name, name)
        archive.write(loader, "runtime/webview2/WebView2Loader.dll")


def icon(dest):
    """A one-image .ico that wraps the PWA's PNG icon (Windows Vista+ reads PNG inside ICO)."""
    png = (ROOT / "app" / "icon-192.png").read_bytes()
    width, height = struct.unpack(">II", png[16:24])
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", width % 256, height % 256, 0, 0, 1, 32, len(png), 6 + 16)
    dest.write_bytes(header + entry + png)
    return dest


def admin_keys_helper(work):
    """ADHDPlayerKeys.exe (docs/adr/0008), or None without a C compiler: then the tray menu has no item for it. CI has
    one (Visual Studio's), and must not publish an exe without the helper. It is C without a runtime library, so that
    nothing but Windows' own user32, kernel32 and advapi32 is loaded into a program that runs as administrator."""
    vswhere = Path(os.environ.get("ProgramFiles(x86)", ""), "Microsoft Visual Studio", "Installer", "vswhere.exe")
    found = subprocess.run([str(vswhere), "-latest", "-products", "*", "-property", "installationPath", "-requires",
                            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"],
                           capture_output=True, text=True).stdout.strip() if vswhere.exists() else ""
    if not found:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            sys.exit("no C compiler for the administrator keys helper")
        print("no C compiler: this exe has no keys over administrator windows")
        return None
    script, helper = work / "helper.cmd", work / "ADHDPlayerKeys.exe"
    script.write_text(f'@call "{Path(found, "VC", "Auxiliary", "Build", "vcvars64.bat")}" >nul || exit /b 1\n'
                      f'@cl /nologo /O1 /GS- /W4 /WX /Fo"{work}\\\\" "{HERE / "admin_keys_helper.c"}" /link /NODEFAULTLIB '
                      f'/ENTRY:start /SUBSYSTEM:WINDOWS /MANIFEST:NO /OUT:"{helper}" '
                      'kernel32.lib user32.lib advapi32.lib\n', encoding="mbcs")
    subprocess.run(["cmd.exe", "/d", "/c", str(script)], check=True)
    return helper


def payload_id():
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT).decode().strip()
        dirty = subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = "unknown", True
    return commit + ("-dirty-" + time.strftime("%Y%m%d%H%M%S") if dirty else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lock", action="store_true",
                        help="rewrite desktop/windows/runtime-lock.json from runtime-requirements.txt and stop")
    if parser.parse_args().lock:
        return lock()
    if sys.platform != "win32" or not CSC.exists():
        sys.exit(f"build on Windows: {CSC} is required")
    started = time.time()
    core, winforms, loader = webview()
    work = HERE / "build"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    packed = work / "payload.zip"
    payload(packed, loader)
    ident = work / "payload-id.txt"
    ident.write_text(payload_id())
    built = work / "build-time.txt"   # SelfUpdate.cs: only a release published after this build is newer
    built.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    helper = admin_keys_helper(work)
    DIST.mkdir(exist_ok=True)
    out = DIST / "ADHDPlayer.exe"
    subprocess.run([str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", f"/out:{out}",
                    f"/win32icon:{icon(work / 'player.ico')}",
                    "/reference:System.dll", "/reference:System.Core.dll", "/reference:System.Management.dll", "/reference:System.Drawing.dll",
                    "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll", "/reference:System.IO.Compression.dll",
                    "/reference:System.IO.Compression.FileSystem.dll",
                    f"/reference:{core}", f"/reference:{winforms}",
                    str(HERE / "Runtime.cs"),   # the other sources are at the end of this list
                    f"/resource:{packed},AdhdPlayer.payload.zip",
                    f"/resource:{ident},AdhdPlayer.payload-id.txt",
                    str(HERE / "Payload.cs"),   # a source file; the others are at the end of this list
                    f"/resource:{built},AdhdPlayer.build-time.txt",
                    *([f"/resource:{helper},AdhdPlayer.AdminKeysHelper.exe"] if helper else []), str(HERE / "AdminKeys.cs"),
                    f"/resource:{core},AdhdPlayer.Microsoft.Web.WebView2.Core.dll",
                    f"/resource:{winforms},AdhdPlayer.Microsoft.Web.WebView2.WinForms.dll",
                    str(HERE / "Shell.cs"), str(HERE / "Frame.cs"), str(HERE / "SelfUpdate.cs"), str(HERE / "Download.cs"), str(HERE / "Migrate.cs"),
                    str(HERE / "GitHubLogin.cs"), str(HERE / "Accounts.cs"), str(HERE / "WorkerStart.cs"),
                    str(HERE / "VolumeStrip.cs"), str(HERE / "KeyCommands.cs")], check=True)
    print(f"{out}: {out.stat().st_size / 2**20:.1f} MB (payload {packed.stat().st_size / 2**20:.1f} MB, "
          f"id {ident.read_text()}), built in {time.time() - started:.0f} s")
    return out


if __name__ == "__main__":
    main()
