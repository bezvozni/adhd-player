"""Install the player's Python packages from the lock, without pip (the Windows exe; docs/adr/0005).

    python.exe runtime_packages.py <runtime-lock.json> <site-packages> [--marker <file>]

The exe carries no Python. Its shell (desktop/windows/exe/Runtime.cs) downloads the official embeddable Python and
then runs this file with it, so only the standard library is used here. Every package in the lock is one wheel on
PyPI with its SHA-256; a wheel is a zip archive that is unpacked into site-packages.

What is already installed at the locked version is left alone, so a player that came with its packages inside the
exe downloads nothing. A package is installed when its .dist-info folder holds RECORD, and RECORD is written last:
an interrupted installation is simply done again on the next start.

Progress goes to stdout, one line per step, for the shell's window:
    step <done> <total> <percent> <name> <version>
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse
from urllib.request import Request, urlopen

HOST = "files.pythonhosted.org"     # PyPI's file host: the only place a package comes from
ATTEMPTS = 3
CHUNK = 256 * 1024


class LockError(ValueError):
    """The lock names something this installer refuses: another host, no hash, not a wheel."""


def normal(name):
    """A package name as PyPI compares names: yt_dlp, yt-dlp and Yt.Dlp are one package."""
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def read_lock(path):
    lock = json.loads(Path(path).read_text(encoding="utf-8"))
    packages = lock.get("packages")
    if not isinstance(packages, list) or not packages:
        raise LockError("the lock lists no packages")
    for package in packages:
        url = urlparse(str(package.get("url")))
        name = PurePosixPath(url.path).name
        if url.scheme != "https" or url.hostname != HOST:
            raise LockError(f"{package.get('name')}: packages come only from https://{HOST}")
        if not name.endswith(".whl") or not re.fullmatch(r"[0-9a-f]{64}", str(package.get("sha256"))):
            raise LockError(f"{package.get('name')}: a wheel with its SHA-256 is required")
        if not package.get("name") or not package.get("version"):
            raise LockError("a package without a name or a version")
    return lock


def installed(site):
    """{name: (version, its .dist-info folder)} of the completely installed packages in site-packages."""
    found = {}
    site = Path(site)
    if not site.is_dir():
        return found
    for info in site.glob("*.dist-info"):
        name, dash, version = info.name[:-len(".dist-info")].rpartition("-")
        if dash and (info / "RECORD").is_file():
            found[normal(name)] = (version, info)
    return found


def missing(lock, site):
    """The locked packages that are not installed at the locked version."""
    have = installed(site)
    return [package for package in lock["packages"]
            if have.get(normal(package["name"]), ("",))[0] != str(package["version"])]


def _inside(site, relative):
    """The path of a wheel member or RECORD line inside site-packages, or None when it would leave the folder."""
    parts = str(relative).replace("\\", "/").split("/")
    # No absolute path ("" before the first slash), no step up, no drive letter.
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    return Path(site).joinpath(*parts)


def remove(site, info):
    """Take one installed package out: the files its RECORD lists, then the folders that became empty."""
    site, info = Path(site), Path(info)
    folders = set()
    try:
        lines = (info / "RECORD").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        target = _inside(site, line.rsplit(",", 2)[0].strip().strip('"'))
        if target is None or info in target.parents:
            continue
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        folders.update(parent for parent in target.parents if site in parent.parents)
    shutil.rmtree(info)    # with RECORD gone the package no longer counts as installed
    for folder in sorted(folders, key=lambda item: len(item.parts), reverse=True):
        cache = folder / "__pycache__"
        if cache.is_dir():
            shutil.rmtree(cache, ignore_errors=True)
        try:
            folder.rmdir()
        except OSError:
            pass    # not empty: another package lives there too


def download(package, folder, opener=urlopen, report=None):
    """One wheel into folder, checked against the lock's SHA-256. A wrong file is deleted, never unpacked."""
    target = Path(folder) / PurePosixPath(urlparse(package["url"]).path).name
    failure = None
    for attempt in range(ATTEMPTS):
        digest, done = hashlib.sha256(), 0
        try:
            request = Request(package["url"], headers={"User-Agent": "adhd-player-runtime"})
            with opener(request, timeout=60) as response, open(target, "wb") as out:
                while True:
                    block = response.read(CHUNK)
                    if not block:
                        break
                    out.write(block)
                    digest.update(block)
                    done += len(block)
                    if report:
                        report(done)
        except OSError as error:
            failure = error
            time.sleep(min(2 * attempt, 5))
            continue
        if digest.hexdigest() == package["sha256"]:
            return target
        target.unlink(missing_ok=True)
        raise LockError(f"{package['name']} {package['version']}: the downloaded file is not the one in the lock")
    target.unlink(missing_ok=True)
    raise OSError(f"{package['name']} {package['version']}: {type(failure).__name__}")


def install(wheel, site):
    """Unpack one wheel into site-packages. Its .dist-info goes last and RECORD at the very end."""
    site = Path(site)
    site.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        plan = []
        for member in members:
            parts = PurePosixPath(member.filename).parts
            if parts and parts[0].endswith(".data"):
                # purelib and platlib are site-packages itself; scripts, headers and data are not needed to import.
                if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                    continue
                parts = parts[2:]
            target = _inside(site, "/".join(parts))
            if target is None:
                raise LockError(f"{Path(wheel).name}: a file outside site-packages ({member.filename})")
            plan.append((member, target, parts[0].endswith(".dist-info"), parts[-1] == "RECORD"))
        if not any(last for _, _, info, last in plan if info):
            raise LockError(f"{Path(wheel).name}: not a wheel (no RECORD)")
        for member, target, _, _ in sorted(plan, key=lambda item: (item[2], item[3])):
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out)


def lock_id(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sync(lock_path, site, marker=None, opener=urlopen, say=None):
    """Bring site-packages to the lock. Returns the packages that were installed (none when all were there)."""
    lock = read_lock(lock_path)
    site = Path(site)
    todo = missing(lock, site)
    total = sum(int(package.get("size") or 0) for package in todo) or 1
    got = 0
    with tempfile.TemporaryDirectory(prefix="adhd-wheels-") as folder:
        for index, package in enumerate(todo):
            def report(done, index=index, package=package, before=got):
                if say:
                    say(f"step {index} {len(todo)} {min(99, 100 * (before + done) // total)} "
                        f"{package['name']} {package['version']}")
            report(0)
            wheel = download(package, folder, opener, report)
            got += int(package.get("size") or 0)
            previous = installed(site).get(normal(package["name"]))
            if previous:
                remove(site, previous[1])
            install(wheel, site)
            wheel.unlink(missing_ok=True)
    left = missing(lock, site)
    if left:
        raise OSError("not installed: " + ", ".join(package["name"] for package in left))
    if marker:
        # The shell compares this with the lock on every start and does not run Python when they are equal.
        temporary = Path(str(marker) + ".part")
        temporary.write_text(lock_id(lock_path), encoding="ascii")
        os.replace(temporary, marker)
    if say:
        say(f"step {len(todo)} {len(todo)} 100 done -")
    return todo


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("lock", type=Path)
    parser.add_argument("site", type=Path)
    parser.add_argument("--marker", type=Path)
    args = parser.parse_args(arguments)
    try:
        sync(args.lock, args.site, args.marker, say=lambda line: print(line, flush=True))
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"error {type(error).__name__}: {error}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
