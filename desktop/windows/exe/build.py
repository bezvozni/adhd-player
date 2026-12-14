"""Build ADHDPlayer.exe (M58) on Windows: one executable that unpacks the player beside itself on first launch.

    python desktop/windows/exe/build.py            # -> desktop/windows/exe/dist/ADHDPlayer.exe

Needs only Windows (the .NET Framework csc.exe that ships with it) and a Python 3.11 x64 to run pip. Everything else is
downloaded into desktop/windows/exe/vendor/ (git-ignored) at pinned versions:

  - embedded Python 3.11 + the worker's packages (runtime-requirements.txt)
  - ffmpeg + ffprobe (downloads and audio analysis)
  - the WebView2 SDK (the window; the WebView2 runtime itself is part of Windows 10/11)

The payload is every tracked file of the checkout except CI and this build folder, plus those runtimes.
"""
import argparse
import hashlib
import io
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
VENDOR = HERE / "vendor"
DIST = HERE / "dist"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")

PYTHON = "3.11.9"   # last 3.11 release with a Windows embeddable zip; the checkout's runtime is 3.11 too
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip"
FFMPEG = "7.1.1"
FFMPEG_URL = f"https://github.com/GyanD/codexffmpeg/releases/download/{FFMPEG}/ffmpeg-{FFMPEG}-essentials_build.zip"
RCLONE = "1.71.1"   # Google Drive audio (drive_audio.py); the checkout used tools\rclone\rclone.exe beside it
RCLONE_URL = f"https://github.com/rclone/rclone/releases/download/v{RCLONE}/rclone-v{RCLONE}-windows-amd64.zip"
WEBVIEW = "1.0.2792.45"
WEBVIEW_URL = f"https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/{WEBVIEW}"

# Never in the payload: CI, the tests, this build, the Electron prototype (#68) and anything private (those are git-ignored anyway).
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


def python_runtime():
    """Embedded Python with site-packages and the player folder (..\\..) on sys.path."""
    target = VENDOR / f"python-{PYTHON}"
    marker = target / ".packages-ok"
    requirements = HERE / "runtime-requirements.txt"
    if marker.exists() and marker.read_text() == requirements.read_text():
        return target
    shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(fetch(PYTHON_URL, f"python-{PYTHON}-embed-amd64.zip")) as archive:
        archive.extractall(target)
    pth = next(target.glob("python3*._pth"))
    zipname = pth.stem + ".zip"
    # The embedded interpreter only sees what this file lists; ..\..\ is the unpacked player folder, so
    # `import music` works from any script and from `python -c`.
    pth.write_text(f"{zipname}\n.\nLib\\site-packages\n..\\..\nimport site\n")
    site = target / "Lib" / "site-packages"
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
                    "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.11",
                    "--implementation", "cp", "--target", str(site), "-r", str(requirements)], check=True)
    for cache in site.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    marker.write_text(requirements.read_text())
    return target


def ffmpeg():
    target = VENDOR / f"ffmpeg-{FFMPEG}"
    if not (target / "ffmpeg.exe").exists():
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(fetch(FFMPEG_URL, f"ffmpeg-{FFMPEG}.zip")) as archive:
            for name in archive.namelist():
                if name.endswith(("/bin/ffmpeg.exe", "/bin/ffprobe.exe", "/LICENSE")):
                    (target / Path(name).name).write_bytes(archive.read(name))
    return target


def rclone():
    target = VENDOR / f"rclone-{RCLONE}"
    if not (target / "rclone.exe").exists():
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(fetch(RCLONE_URL, f"rclone-{RCLONE}.zip")) as archive:
            for name in archive.namelist():
                if name.endswith("/rclone.exe"):
                    (target / "rclone.exe").write_bytes(archive.read(name))
    return target / "rclone.exe"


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


def add_tree(archive, folder, prefix):
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != ".packages-ok":
            archive.write(path, prefix + path.relative_to(folder).as_posix())


def payload(dest, python, ffmpeg_dir, loader, with_ffmpeg, rclone_exe=None):
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name in tracked_files():
            archive.write(ROOT / name, name)
        add_tree(archive, python, "runtime/python/")
        if with_ffmpeg:
            for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE"):
                if (ffmpeg_dir / name).exists():
                    archive.write(ffmpeg_dir / name, "runtime/tools/ffmpeg/bin/" + name)
        archive.write(loader, "runtime/webview2/WebView2Loader.dll")
        if rclone_exe:
            archive.write(rclone_exe, "runtime/tools/rclone/rclone.exe")


def icon(dest):
    """A one-image .ico that wraps the PWA's PNG icon (Windows Vista+ reads PNG inside ICO)."""
    png = (ROOT / "app" / "icon-192.png").read_bytes()
    width, height = struct.unpack(">II", png[16:24])
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", width % 256, height % 256, 0, 0, 1, 32, len(png), 6 + 16)
    dest.write_bytes(header + entry + png)
    return dest


def payload_id():
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], cwd=ROOT).decode().strip()
        dirty = subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = "unknown", True
    return commit + ("-dirty-" + time.strftime("%Y%m%d%H%M%S") if dirty else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-ffmpeg", action="store_true", help="leave ffmpeg and rclone out (smaller exe, no downloads)")
    args = parser.parse_args()
    if sys.platform != "win32" or not CSC.exists():
        sys.exit(f"build on Windows: {CSC} is required")
    started = time.time()
    python = python_runtime()
    ffmpeg_dir = None if args.no_ffmpeg else ffmpeg()
    core, winforms, loader = webview()
    work = HERE / "build"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    packed = work / "payload.zip"
    payload(packed, python, ffmpeg_dir, loader, not args.no_ffmpeg, None if args.no_ffmpeg else rclone())
    ident = work / "payload-id.txt"
    ident.write_text(payload_id())
    built = work / "build-time.txt"   # SelfUpdate.cs: only a release published after this build is newer
    built.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    DIST.mkdir(exist_ok=True)
    out = DIST / "ADHDPlayer.exe"
    subprocess.run([str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+", f"/out:{out}",
                    f"/win32icon:{icon(work / 'player.ico')}",
                    "/reference:System.dll", "/reference:System.Core.dll", "/reference:System.Management.dll", "/reference:System.Drawing.dll",
                    "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll", "/reference:System.IO.Compression.dll",
                    "/reference:System.IO.Compression.FileSystem.dll",
                    f"/reference:{core}", f"/reference:{winforms}",
                    f"/resource:{packed},AdhdPlayer.payload.zip",
                    f"/resource:{ident},AdhdPlayer.payload-id.txt",
                    f"/resource:{built},AdhdPlayer.build-time.txt",
                    f"/resource:{core},AdhdPlayer.Microsoft.Web.WebView2.Core.dll",
                    f"/resource:{winforms},AdhdPlayer.Microsoft.Web.WebView2.WinForms.dll",
                    str(HERE / "Shell.cs"), str(HERE / "Frame.cs"), str(HERE / "SelfUpdate.cs"), str(HERE / "Download.cs"), str(HERE / "Migrate.cs"),
                    str(HERE / "GitHubLogin.cs"), str(HERE / "Accounts.cs")], check=True)
    print(f"{out}: {out.stat().st_size / 2**20:.1f} MB (payload {packed.stat().st_size / 2**20:.1f} MB, "
          f"id {ident.read_text()}), built in {time.time() - started:.0f} s")
    return out


if __name__ == "__main__":
    main()
