"""Prepare an update ahead of its moment (#330 step 11, rule U4): check, stage, diff and fetch the wheels while the
music plays, so nothing in the live tree changes before the moment comes.

    stage(data, sha, root)   checks a GitHub zipball of `sha` and unpacks it into cache/update/stage/<sha>/, with a
                             manifest of every file's SHA-256 written last; a partial stage never counts
    plan(folder, root)       what the swap would write and delete, compared with the disk itself (no GitHub compare,
                             so no 404 for an unknown commit and no "?" past 300 files; a name the disk holds only
                             in another case is written too), and the change's classes
                             (updater/rules.py U6, with the live host compared too)
    prefetch_wheels(...)     downloads the wheels a changed runtime lock needs into cache/update/wheels/

Checks before anything is staged: every member's CRC, one top folder named after the commit, plain member paths,
the files a worker needs, and every worker .py compiles. A full disk is refused before writing (free space for twice
the unpacked size plus a margin), and a disk that fills up during the write leaves nothing behind.
"""

import errno
import hashlib
import importlib.util
import io
import json
import os
import shutil
import zipfile
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from updater import rules, source

STAGE = Path("cache") / "update" / "stage"
WHEELS = Path("cache") / "update" / "wheels"
MANIFEST = "manifest.json"
REQUIRED = ("music.py", "updates.py", "server.py", "player.html")
SPACE_MARGIN = 50 * 1024 * 1024
LOCK = "desktop/windows/runtime-lock.json"


class StageError(Exception):
    """The archive is not a whole, sound commit: nothing was staged."""


class NoSpace(StageError):
    """Not enough free disk for the stage: nothing was staged."""


def _sha(sha):
    if not isinstance(sha, str) or not source.SHA.fullmatch(sha):
        raise StageError("a full commit sha is required")


def members(archive, sha):
    """{path: ZipInfo} of the archive's files, paths relative to its one top folder. KEEP paths (in any case) are
    left out, as the swap never writes them. Refused: two names that are one file on Windows (they differ only in
    case), one folder spelled in two cases, and a name that is a file and a folder at once."""
    _sha(sha)
    try:
        bad = archive.testzip()
    except (NotImplementedError, zipfile.BadZipFile, EOFError, OSError) as error:
        raise StageError(f"an unreadable member: {error}") from None
    if bad is not None:
        raise StageError(f"a damaged member: {bad}")
    tops = {info.filename.split("/", 1)[0] for info in archive.infolist()}
    if len(tops) != 1:
        raise StageError("the archive must hold one top folder")
    top = tops.pop()
    tail = top.rsplit("-", 1)[-1]
    if len(tail) < 7 or not sha.startswith(tail):
        raise StageError(f"the archive is not of commit {sha[:7]}")
    found = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        path = info.filename.split("/", 1)[1] if "/" in info.filename else ""
        if path.lower().startswith(rules.KEEP):
            continue
        if not rules.writable(path):
            raise StageError(f"a path the swap would refuse: {path!r}")
        found[path] = info
    seen, folders, spelled = {}, set(), {}
    for path in found:
        key = path.casefold()
        if key in seen:
            raise StageError(f"two names for one file on Windows: {seen[key]!r} and {path!r}")
        seen[key] = path
        parts = key.split("/")
        folders.update("/".join(parts[:end]) for end in range(1, len(parts)))
    clash = sorted(set(seen) & folders)
    if clash:
        raise StageError(f"a name that is a file and a folder: {seen[clash[0]]!r}")
    for path in sorted(found):
        parts = path.split("/")
        for end in range(1, len(parts)):
            folder = "/".join(parts[:end])
            if spelled.setdefault(folder.casefold(), folder) != folder:
                raise StageError(f"one folder spelled two ways: {spelled[folder.casefold()]!r} and {folder!r}")
    return found


def verify(archive, found):
    missing = [name for name in REQUIRED if name not in found]
    if missing:
        raise StageError("files a worker needs are missing: " + ", ".join(missing))
    for path, info in sorted(found.items()):
        if path.endswith(".py") and rules.classify(path) == "worker":
            try:
                compile(archive.read(info), path, "exec", dont_inherit=True)
            except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
                raise StageError(f"{path} does not compile: {error}") from None


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as out:
        out.write(data)


def read_manifest(folder):
    try:
        manifest = json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        return None
    return manifest


def staged(root, sha):
    """The finished stage of `sha`, or None."""
    _sha(sha)
    folder = Path(root) / STAGE / sha
    manifest = read_manifest(folder)
    return folder if manifest and manifest.get("sha") == sha else None


def stage(data, sha, root, disk_usage=shutil.disk_usage, write=_write):
    """Check the zipball `data` of `sha` and stage it under root; returns the stage folder. A stage already finished
    for that sha is kept as it is. Other stages are removed once this one is finished."""
    root = Path(root)
    done = staged(root, sha)   # refuses anything but a full sha, before any path is built from it
    if done:
        return done
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise StageError(f"not a zip archive: {error}") from None
    found = members(archive, sha)
    verify(archive, found)
    base = root / STAGE
    base.mkdir(parents=True, exist_ok=True)
    need = 2 * sum(info.file_size for info in found.values()) + SPACE_MARGIN
    free = disk_usage(base).free
    if free < need:
        raise NoSpace(f"{free // 2**20} MB free, {need // 2**20} MB needed")
    folder, partial = base / sha, base / (sha + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    try:
        hashes = {}
        for path, info in found.items():
            content = archive.read(info)
            write(partial / "files" / path, content)
            hashes[path] = hashlib.sha256(content).hexdigest()
        manifest = {"sha": sha, "root": str(root), "files": hashes}
        write(partial / MANIFEST, json.dumps(manifest, sort_keys=True).encode("utf-8"))
        shutil.rmtree(folder, ignore_errors=True)
        os.replace(partial, folder)
    except OSError as error:
        shutil.rmtree(partial, ignore_errors=True)
        if error.errno == errno.ENOSPC:
            raise NoSpace("the disk filled up while staging") from None
        raise
    for other in base.iterdir():
        if other.name != sha:
            try:   # the manifest first: a removal that a locked file stops halfway never leaves a stage that counts
                (other / MANIFEST).unlink()
            except OSError:
                pass
            shutil.rmtree(other, ignore_errors=True)
    return folder


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def local_hashes(root, paths):
    """{path: SHA-256} of the files among `paths` that the disk holds now."""
    found = {}
    for path in paths:
        try:
            found[path] = file_hash(Path(root) / path)
        except OSError:
            continue
    return found


def _names(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def folds(a, b):
    """`a` and `b` name one file on Windows (NTFS folds ASCII letters only; "straße" and "strasse" stay two files)."""
    return a.isascii() and b.isascii() and a.lower() == b.lower()


def on_disk(root, path, cache=None):
    """The name the disk holds for `path`, each part matched exactly or else without case (Windows folds case, so a
    folder or file that differs only in case is the same one there), and the other names in its folder that fold to
    the same final part; (None, []) when a part is missing. Windows' rule holds on every system, as the exe's folder
    is a Windows one."""
    folder, parts, names = Path(root), [], []
    for part in path.split("/"):
        if cache is None:
            names = _names(folder)
        else:
            if str(folder) not in cache:
                cache[str(folder)] = _names(folder)
            names = cache[str(folder)]
        if part in names:
            hit = part
        else:
            folded = sorted(name for name in names if folds(name, part))
            if not folded:
                return None, []
            hit = folded[0]
        parts.append(hit)
        folder = folder / hit
    final = path.rsplit("/", 1)[-1]
    prefix = "/".join(parts[:-1])
    others = sorted((prefix + "/" if prefix else "") + name for name in names
                    if name != parts[-1] and folds(name, final))
    return "/".join(parts), others


def recased(root, paths):
    """The paths among `paths` that the disk holds only under another case (in a folder or the file's own name):
    their bytes may be equal, but the swap writes them so that the disk takes the commit's names (Python's import on
    Windows checks case, also when no previous manifest names the old one)."""
    found, cache = [], {}
    for path in paths:
        name, others = on_disk(root, path, cache)
        if (name is not None and name != path) or others:
            found.append(path)
    return found


def previous_manifest(root):
    """The paths the last update brought (.source-manifest), so only those may be deleted (U8). None yet: none."""
    try:
        files = json.loads((Path(root) / ".source-manifest").read_text(encoding="utf-8")).get("files")
    except (OSError, ValueError, AttributeError):
        return set()
    return {path for path in files if isinstance(path, str)} if isinstance(files, (list, dict)) else set()


def _text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def plan(folder, root):
    """What the swap of this stage would do: {"sha", "writes", "deletes", "classes", "host"}."""
    folder, root = Path(folder), Path(root)
    manifest = read_manifest(folder)
    if not manifest:
        raise StageError("the stage is not finished")
    new = manifest["files"]
    previous = previous_manifest(root)
    current = local_hashes(root, set(new) | previous)
    writes, deletes = rules.exact_writes(previous, new, current)
    writes = sorted(set(writes) | {p for p in recased(root, new) if rules.writable(p)})
    host = "player.html" in writes and rules.host_changed(_text(root / "player.html"),
                                                         _text(folder / "files" / "player.html"))
    kinds = rules.classes(writes + deletes, host)
    return {"sha": manifest.get("sha"), "writes": writes, "deletes": deletes, "classes": sorted(kinds), "host": host}


def _packages(root):
    installer = Path(root) / "desktop" / "windows" / "runtime_packages.py"
    spec = importlib.util.spec_from_file_location("runtime_packages", installer)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prefetch_wheels(folder, root, opener=urlopen, packages=None):
    """Download, checked by SHA-256, the wheels the staged runtime lock needs that the player's own Python lacks, into
    cache/update/wheels/; returns their paths. A checkout without the exe's Python changes no packages: nothing."""
    folder, root = Path(folder), Path(root)
    lock = folder / "files" / LOCK
    site = root / "runtime" / "python" / "Lib" / "site-packages"
    if not lock.is_file() or not site.is_dir():
        return []
    packages = packages or _packages(root)
    wanted = packages.missing(packages.read_lock(lock), site)
    target = root / WHEELS
    target.mkdir(parents=True, exist_ok=True)
    have = {path.name: path for path in target.glob("*.whl")}
    fetched = []
    for package in wanted:
        name = Path(urlparse(package["url"]).path).name   # as runtime_packages.download names it
        if name in have and file_hash(have[name]) == package["sha256"]:
            fetched.append(have[name])
            continue
        fetched.append(packages.download(package, target, opener=opener))
    return fetched
