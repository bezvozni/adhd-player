"""Write a staged update into the live folder exactly, with a backup and a journal (#330 step 12, rules U7, U8, U13).

    swap(folder, root)   writes the stage's changed files and deletes what the previous update brought and the new
                         commit no longer has, as stage.plan() says; returns what it did
    finish(root)         completes a swap whose files are all written: .source-manifest, then .source-sha
    undo(root)           puts back what a cut-off swap changed, from its backup
    restore(root, name)  the same from the latest swap's backup once it was done, for a rollback after a failed
                         start (step 14); a hand edit made after that swap is not in any backup and is lost

Before the first write, every file the swap will overwrite or delete, and .source-sha and .source-manifest, are copied
into cache/update/backups/<number>-<time>-<old commit>/ with a record of what to put back, so a change made by hand
is never lost (#109). The number grows with each swap, whatever the clock says, and the newest BACKUPS_KEPT are kept.
The journal cache/update/journal.json names the backup and its phase: "begun" while files are written, "written" when
every file is, "done" at the end. A start that finds a journal of this folder that is not done finishes or undoes it
(recover(), by rules.recover_action; step 13 calls it before the worker loads).

Each file is checked against the stage manifest's SHA-256 as it is copied, flushed to the disk, and goes in through a
temporary file and os.replace, ui/ and app/ first and player.html last. Windows folds the case of ASCII letters: a
folder or file that the disk holds under another case is renamed to the commit's spelling (an open-for-writing would
keep the old case, and Python's import checks it). A file that becomes a folder of the same name, or the reverse, is
deleted before the writes; anything the update did not bring standing in the way stops the swap before it starts.
.source-sha is written last, and a restore gives it back its own
modification time, which Payload.cs compares with the exe's build time.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import time
from pathlib import Path

from updater import rules, stage

UPDATE = Path("cache") / "update"
JOURNAL = UPDATE / "journal.json"
BACKUPS = UPDATE / "backups"
RECORD = "backup.json"
NEXT_MANIFEST = "next-manifest.json"
SOURCE_SHA = ".source-sha"
SOURCE_MANIFEST = ".source-manifest"
TMP = ".swap-tmp"
TRIES = 5          # a file another process holds open for a moment (Windows refuses to replace it) is tried again
TRY_AFTER = 0.2
NAME_MAX = 255     # bytes of one name on NTFS and most Linux disks (names here are ASCII)
NUMBER = re.compile(r"(\d{6})-")
HEX = re.compile(r"[0-9a-f]{7,40}")


class SwapError(Exception):
    """The swap did not finish: what it had changed is put back, or (if every file was written) the next start
    finishes it."""


def _retry(action, *args):
    for attempt in range(TRIES):
        try:
            return action(*args)
        except PermissionError:
            if attempt == TRIES - 1:
                raise
            time.sleep(TRY_AFTER)


def _flush(path):
    """Make the file's bytes durable before a journal phase relies on them (a power cut keeps NTFS's names, not
    necessarily its data)."""
    with open(path, "r+b") as out:
        os.fsync(out.fileno())


def _write_bytes(path, data):
    with open(path, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def _copy(source, target):
    shutil.copy2(source, target)   # keeps the modification time
    os.chmod(target, stat.S_IREAD | stat.S_IWRITE)   # a read-only copy could not be flushed, or removed on Windows
    _flush(target)


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + TMP)
    _write_bytes(tmp, data)
    _retry(os.replace, tmp, path)


def _json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def journal(root):
    """The swap journal, or None."""
    return _json(Path(root) / JOURNAL)


def _set_phase(root, record, phase):
    record = dict(record, phase=phase)
    _atomic(Path(root) / JOURNAL, json.dumps(record, sort_keys=True).encode("utf-8"))
    return record


def _key(root):
    """The folder as the journal names it: one spelling however a caller writes it (relative, another case on
    Windows), so a pending journal is never missed."""
    return os.path.normcase(os.path.realpath(root))


def _pending(root):
    return rules.recover_action(journal(root), _key(root), None) != "none"


def recover(root, heartbeat_age=None):
    """What a start does with this folder's journal (U13): finishes or undoes a swap that is not done, or waits while
    a live helper's heartbeat is younger than rules.HEARTBEAT_LIVE. Returns the action, as rules.recover_action."""
    action = rules.recover_action(journal(root), _key(root), heartbeat_age)
    if action == "finish":
        finish(root)
    elif action == "undo":
        undo(root)
    return action


def _inside(root, path):
    """`path` (relative) is plain, writable and, symbolic links resolved, still inside root and outside KEEP."""
    if not rules.writable(path):
        return False
    base = os.path.realpath(root)
    real = os.path.realpath(os.path.join(base, path))
    return real.startswith(base + os.sep) and rules.writable(os.path.relpath(real, base).replace(os.sep, "/"))


def _unlock(path):
    """Windows refuses to replace or remove a read-only file: clear the bit first (POSIX does not mind)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return
    if stat.S_ISREG(mode) and not mode & stat.S_IWRITE:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def _link(path):
    """A symbolic link, or on Windows any reparse point (a junction is one; Python 3.11 does not call it a link)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _held(folder):
    """What `folder` holds besides folders, never looking through a link: its files and its links, relative to it."""
    found, stack = [], [Path(folder)]
    while stack:
        current = stack.pop()
        for name in stage._names(current):
            path = current / name
            if path.is_dir() and not _link(path):
                stack.append(path)
            else:
                found.append(path.relative_to(folder).as_posix())
    return found


def _clear_empty(folder):
    """Remove every empty folder under `folder` and `folder` itself if it ends up empty, never through a link; files
    are never touched."""
    folder = Path(folder)
    if _link(folder) or not folder.is_dir():
        return
    for name in stage._names(folder):
        _clear_empty(folder / name)
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _put(root, path, write, recase=True):
    """Write `path` through a temporary file and os.replace, after removing any other name in its folder that is the
    same file on Windows (with `recase`), so the disk takes this spelling. `write(tmp)` fills the temporary file."""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    for name in stage._names(target.parent) if recase else ():
        if name != target.name and stage.folds(name, target.name) and (target.parent / name).is_file():
            _unlock(target.parent / name)
            _retry(os.remove, target.parent / name)
    tmp = target.with_name(target.name + TMP)
    write(tmp)
    _unlock(target)
    _retry(os.replace, tmp, target)


def _remove(root, path):
    """Remove the file and every folder above it that is left empty, up to root."""
    target = Path(root) / path
    _unlock(target)
    try:
        _retry(os.remove, target)
    except (FileNotFoundError, NotADirectoryError):   # gone already, or a file stands where its folder would be
        pass
    folder = target.parent
    while folder != Path(root):
        try:
            folder.rmdir()
        except OSError:
            break
        folder = folder.parent


def _renames(root, paths):
    """[(parent, old, new)]: folders the disk holds under another case than the commit, parents first. `parent` is
    spelled as the commit spells it, which it is by the time the rename runs."""
    found, done = [], set()
    for path in sorted(paths):
        folder, parts = Path(root), path.split("/")[:-1]
        for end, part in enumerate(parts):
            parent = "/".join(parts[:end])
            names = stage._names(folder)
            if part in names:
                folder = folder / part
                continue
            folded = sorted(name for name in names if stage.folds(name, part) and (folder / name).is_dir())
            if not folded:
                break
            key = (parent + "/" + part).lower()
            if key not in done:
                done.add(key)
                found.append((parent, folded[0], part))
            folder = folder / folded[0]
    return found


def _backups(root):
    base = Path(root) / BACKUPS
    try:
        return sorted(p.name for p in base.iterdir() if p.is_dir())
    except OSError:
        return []


def _number(name):
    match = NUMBER.match(name)
    return (int(match.group(1)) if match else -1, name)


def _backup_name(root, now, old):
    numbers = [int(m.group(1)) for m in map(NUMBER.match, _backups(root)) if m]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    return f"{max(numbers, default=0) + 1:06d}-{stamp}-{old[:12] if HEX.fullmatch(old) else 'none'}"


def _old_sha(root):
    try:
        return Path(root, SOURCE_SHA).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _refused(root, plan, files):
    """The first path of `plan` the swap must not touch, or None."""
    writes, deletes = plan["writes"], plan["deletes"]
    previous = stage.previous_manifest(root)
    kept = {f.lower() for f in files}
    for path in writes:   # the temporary name beside it must fit in a name too
        if path not in files or not _inside(root, path) or len(path.rsplit("/", 1)[-1] + TMP) > NAME_MAX:
            return path
    for path in deletes:   # U8: only what the previous update brought, and never a file of the new commit
        if path not in previous or path.lower() in kept or not _inside(root, path):
            return path
    return None


def _under(path, folder):
    return path.lower().startswith(folder.lower() + "/")


def _in_the_way(root, writes, deletes):
    """A file of the commit whose place a folder holds, or a folder of the commit whose place a file holds, that the
    deletes do not clear first (a listener's file in it, or one the previous update did not bring); or None."""
    gone = {d.lower() for d in deletes}
    for path in writes:
        parts = path.split("/")
        for end in range(1, len(parts)):
            name, _ = stage.on_disk(root, "/".join(parts[:end]))
            if name is not None and (Path(root) / name).is_file() and name.lower() not in gone:
                return path
        name, _ = stage.on_disk(root, path)
        if name is not None and (Path(root) / name).is_dir() and not _link(Path(root) / name):
            if any(f"{name}/{p}".lower() not in gone for p in _held(Path(root) / name)):
                return path
    for path in deletes:   # a file the previous update brought that has become a folder since
        name, _ = stage.on_disk(root, path)
        if name is not None and (Path(root) / name).is_dir():
            return path
    for path in writes:   # a folder (or anything but a file) where the write's temporary file goes
        tmp = Path(root) / (path + TMP)
        if os.path.lexists(tmp) and (_link(tmp) or not tmp.is_file()):
            return path
    return None


def swap(folder, root, plan=None, now=None, beat=None):
    """Write the stage in `folder` into `root`. Returns {"sha", "written", "deleted", "backup"}. Raises SwapError; a
    journal of this folder that is not done is refused (recover it first)."""
    folder, root = Path(folder), Path(root)
    now = time.time() if now is None else now
    if _pending(root):
        raise SwapError("a swap that is not done waits for recovery")
    manifest = stage.read_manifest(folder)
    if not manifest:
        raise SwapError("the stage is not finished")
    plan = plan or stage.plan(folder, root)
    sha, files = manifest["sha"], manifest["files"]
    writes, deletes = rules.write_order(plan["writes"]), sorted(plan["deletes"])
    refused = _refused(root, {"writes": writes, "deletes": deletes}, files)
    if refused is not None:
        raise SwapError(f"a path the swap refuses: {refused!r}")
    blocked = _in_the_way(root, writes, deletes)
    if blocked is not None:
        raise SwapError(f"something the update did not bring stands where {blocked!r} goes")
    # A file that becomes a folder, or the reverse: its delete runs before the writes.
    first = [d for d in deletes if any(_under(w, d) or _under(d, w) for w in writes)]
    later = [d for d in deletes if d not in first]

    # What to put back: every file on disk under a name the swap replaces or removes, in its own spelling.
    saved, cache = [], {}
    for path in writes + deletes:
        name, others = stage.on_disk(root, path, cache)
        saved.extend(p for p in ([name] if name is not None else []) + others if (root / p).is_file())
    saved = sorted(set(saved))
    renames = _renames(root, writes)
    for parent, old, new in renames:
        if os.path.islink(root / parent / old) or not _inside(root, f"{parent}/{old}".lstrip("/")):
            raise SwapError(f"a folder the swap refuses to rename: {parent}/{old}")
    outside = [p for p in saved if not _inside(root, p)]
    if outside:
        raise SwapError(f"a path the swap refuses: {outside[0]!r}")
    record = {"root": _key(root), "sha": sha, "from": _old_sha(root), "at": now, "writes": writes, "deletes": deletes,
              "saved": saved, "renames": renames,
              "meta": [name for name in rules.FINISH_ORDER if (root / name).is_file()]}
    name = _backup_name(root, now, record["from"])
    backup = root / BACKUPS / name
    try:
        for path in saved + record["meta"]:
            (backup / "files" / path).parent.mkdir(parents=True, exist_ok=True)
            _copy(root / path, backup / "files" / path)
        next_manifest = {"sha": sha, "files": dict(sorted(files.items()))}
        _atomic(backup / NEXT_MANIFEST, json.dumps(next_manifest, sort_keys=True).encode("utf-8"))
        _atomic(backup / RECORD, json.dumps(record, sort_keys=True).encode("utf-8"))
        record = _set_phase(root, dict(record, backup=name), "begun")
    except OSError as error:
        shutil.rmtree(backup, ignore_errors=True)
        raise SwapError(f"the backup failed, nothing was written: {error}") from None

    try:
        for path in first:
            name_now, _ = stage.on_disk(root, path)
            if name_now is not None:
                _remove(root, name_now)
        for path in writes:   # a folder that becomes a file: what is left of it holds no file by now
            name_now, _ = stage.on_disk(root, path)
            if name_now is not None:
                _clear_empty(root / name_now)
        for parent, old, new in renames:
            if old in stage._names(root / parent):   # a folder the deletes above emptied away needs no rename
                _retry(os.rename, root / parent / old, root / parent / new)
        for path in writes:
            if not _inside(root, path):   # checked again now that folders carry the commit's spelling
                raise SwapError(f"a path the swap refuses: {path!r}")
            data = (folder / "files" / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != files[path]:
                raise SwapError(f"{path} in the stage does not match its manifest")
            _put(root, path, lambda tmp, data=data: _write_bytes(tmp, data))
            if beat:
                beat()
        for path in later:
            name_now, _ = stage.on_disk(root, path)
            if name_now is not None:
                _remove(root, name_now)
        record = _set_phase(root, record, "written")
    except Exception as error:   # a failed write, a bad stage file, or a beat that raised
        try:
            undo(root)
        except (OSError, SwapError) as failed:   # the journal still says "begun": the next start undoes it
            raise SwapError(f"the swap failed ({error}); its undo too ({failed}), the next start undoes it") from None
        raise SwapError(f"the swap failed and was undone: {error}") from None
    try:
        finish(root)
    except OSError as error:
        raise SwapError(f"every file is written; the next start finishes the swap: {error}") from None
    return {"sha": sha, "written": len(writes), "deleted": len(deletes), "backup": name}


def finish(root):
    """Complete this folder's swap whose files are all written: .source-manifest, then .source-sha, then the journal
    is done and backups beyond the newest BACKUPS_KEPT go, and any a cut-off swap left unfinished."""
    root = Path(root)
    record = journal(root)
    if not record or record.get("root") != _key(root) or record.get("phase") != "written":
        raise SwapError("no written swap of this folder to finish")
    backup = root / BACKUPS / record["backup"]
    _atomic(root / SOURCE_MANIFEST, (backup / NEXT_MANIFEST).read_bytes())
    _atomic(root / SOURCE_SHA, record["sha"].encode("utf-8"))
    _set_phase(root, record, "done")
    base, names = root / BACKUPS, _backups(root)
    whole = sorted((n for n in names if (base / n / RECORD).is_file() or n == record["backup"]), key=_number)
    drop = [n for n in names if n not in whole] + whole[:-rules.BACKUPS_KEPT]
    for old in drop:   # the journal's own backup has the highest number, so it is never among them
        shutil.rmtree(base / old, ignore_errors=True)


def _whole(record, backup):
    """Every file the record would put back is in the backup."""
    return all((backup / "files" / path).is_file() for path in record["saved"] + record["meta"])


def _put_back_blocked(root, record):
    """A saved file that cannot go back because something the swap did not write holds its place (a file put into a
    folder the swap made, or a file where its folder goes); or None."""
    root = Path(root)
    written = {w.lower() for w in record["writes"]}
    for path in record["writes"] + record["saved"]:
        if not _inside(root, path):   # a folder turned into a link since the swap
            return path
    for path in record["writes"]:   # a written file that became a link: the restore would write through it
        if _link(root / path):
            return path
    for path in record["saved"]:
        target = root / path
        if target.is_dir():
            if _link(target) or any(f"{path}/{p}".lower() not in written for p in _held(target)):
                return path
        tmp = root / (path + TMP)
        if os.path.lexists(tmp) and (_link(tmp) or not tmp.is_file()):
            return path
        parts = path.split("/")
        for end in range(1, len(parts)):   # each folder it goes back into: absent, or a plain folder
            parent = root.joinpath(*parts[:end])
            if "/".join(parts[:end]).lower() in written or not os.path.lexists(parent):
                continue
            if _link(parent) or not parent.is_dir():
                return path
    return None


def _put_back(root, record, backup):
    """Undo what `record` describes, from `backup`. Safe to run again after it was cut off."""
    root = Path(root)
    for path in record["writes"] + record["saved"] + record["meta"]:
        tmp = root / (path + TMP)
        try:   # a temporary file a cut-off write left behind; one that is there but cannot go yet fails the undo
            _unlock(tmp)
            _retry(os.remove, tmp)
        except OSError:
            if os.path.lexists(tmp):
                raise
    for path in record["writes"]:
        if _link(root / path) or not (root / path).is_dir():   # a folder there is the old one, not cleared yet
            _remove(root, path)
    for path in record["saved"]:   # a folder of the swap where a file goes back: it holds no file by now
        if (root / path).is_dir():
            _clear_empty(root / path)
    for parent, old, new in reversed(record["renames"]):
        names = stage._names(root / parent)
        if new in names and old not in names:
            _retry(os.rename, root / parent / new, root / parent / old)
    # Every written name is gone by now (on Windows in any case), so each saved one goes back under its own spelling,
    # also two that a disk which keeps case held side by side.
    for path in record["saved"] + record["meta"]:
        _put(root, path, lambda tmp, path=path: _copy(backup / "files" / path, tmp), recase=False)
    for name in rules.FINISH_ORDER:
        if name not in record["meta"]:
            _remove(root, name)


def undo(root):
    """Put back what this folder's swap in the journal changed, if it is not done, and mark it done. False when there
    is nothing to undo."""
    root = Path(root)
    record = journal(root)
    if not _pending(root):
        return False
    if not isinstance(record.get("backup"), str):
        raise SwapError("the journal names no backup: nothing was put back")
    backup = root / BACKUPS / record["backup"]
    if not _whole(record, backup):
        raise SwapError("the backup is not whole: nothing was put back")
    _put_back(root, record, backup)
    _set_phase(root, dict(record, undone=True), "done")
    return True


def restore(root, name):
    """Put back the folder as it was before the swap that made backup `name`: only the latest swap, once done."""
    root = Path(root)
    backup = root / BACKUPS / name
    record = _json(backup / RECORD)
    if not record or record.get("root") != _key(root) or not _whole(record, backup):
        raise SwapError(f"no whole backup {name!r} of this folder")
    if _pending(root):
        raise SwapError("a swap that is not done waits for recovery")
    last = journal(root) or {}
    if last.get("backup") != name or last.get("undone") or _old_sha(root) != record["sha"]:
        raise SwapError(f"backup {name!r} is not of the latest swap")
    blocked = _put_back_blocked(root, record)
    if blocked is not None:
        raise SwapError(f"something the update did not bring stands where {blocked!r} goes back")
    _set_phase(root, dict(record, backup=name, restoring=True), "begun")
    _put_back(root, record, backup)
    _set_phase(root, dict(record, backup=name, undone=True), "done")
