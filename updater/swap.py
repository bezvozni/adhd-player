"""Write a staged update into the live folder exactly, with a backup and a journal (#330 step 12, rules U7, U8, U13).

    swap(folder, root)   writes the stage's changed files and deletes what the previous update brought and the new
                         commit no longer has, as stage.plan() says; returns what it did
    finish(root)         completes a swap whose files are all written: .source-manifest, then .source-sha
    undo(root)           puts back what a cut-off swap changed, from its backup
    restore(root, name)  the same from a kept backup, for a rollback after the swap was done (step 14)

Before the first write, every file the swap will overwrite or delete, and .source-sha and .source-manifest, are copied
into cache/update/backups/<time>-<old commit>/ with a record of what to put back (the last BACKUPS_KEPT are kept), so a
change made by hand is never lost (#109). The journal cache/update/journal.json names the backup and its phase:
"begun" while files are written, "written" when every file is, "done" at the end. A start that finds a journal that
is not done finishes or undoes it (rules.recover_action; step 13 calls it before the worker loads).

Each file is checked against the stage manifest's SHA-256 as it is copied and goes in through a temporary file and
os.replace, ui/ and app/ first and player.html last. Windows folds case: a folder or file that the disk holds under
another case is renamed to the commit's spelling (an open-for-writing would keep the old case, and Python's import
checks it). .source-sha is written last, and a restore gives it back its own modification time, which Payload.cs
compares with the exe's build time.
"""

import hashlib
import json
import os
import shutil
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


class SwapError(Exception):
    """The swap did not happen: what it had changed is put back."""


def _retry(action, *args):
    for attempt in range(TRIES):
        try:
            return action(*args)
        except PermissionError:
            if attempt == TRIES - 1:
                raise
            time.sleep(TRY_AFTER)


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + TMP)
    with open(tmp, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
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


def _inside(root, path):
    """`path` (relative) is plain, writable and, symbolic links resolved, still inside root."""
    if not rules.writable(path):
        return False
    base = os.path.realpath(root)
    return os.path.realpath(os.path.join(base, path)).startswith(base + os.sep)


def _put(root, path, write, recase=True):
    """Write `path` through a temporary file and os.replace, after removing any other name in its folder that folds to
    the same one (with `recase`), so the disk takes this spelling. `write(tmp)` fills the temporary file."""
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    for name in stage._names(target.parent) if recase else ():
        if name != target.name and name.casefold() == target.name.casefold() and (target.parent / name).is_file():
            _retry(os.remove, target.parent / name)
    tmp = target.with_name(target.name + TMP)
    write(tmp)
    _retry(os.replace, tmp, target)


def _remove(root, path):
    """Remove the file and every folder above it that is left empty, up to root."""
    target = Path(root) / path
    try:
        _retry(os.remove, target)
    except FileNotFoundError:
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
            folded = sorted(name for name in names if name.casefold() == part.casefold())
            if not folded:
                break
            key = (parent + "/" + part).casefold()
            if key not in done:
                done.add(key)
                found.append((parent, folded[0], part))
            folder = folder / folded[0]
    return found


def _backup_name(root, now, old):
    base = Path(root) / BACKUPS
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    name = f"{stamp}-{(old or 'none')[:12]}"
    count = 1
    while (base / name).exists():
        count += 1
        name = f"{stamp}-{(old or 'none')[:12]}-{count}"
    return name


def _old_sha(root):
    try:
        return Path(root, SOURCE_SHA).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def swap(folder, root, plan=None, now=None, beat=None):
    """Write the stage in `folder` into `root`. Returns {"sha", "written", "deleted", "backup"}. Raises SwapError after
    putting back what it changed; a journal from another swap that is not done is refused (recover it first)."""
    folder, root = Path(folder), Path(root)
    now = time.time() if now is None else now
    pending = journal(root)
    if rules.recover_action(pending, str(root), None) != "none":
        raise SwapError("a swap that is not done waits for recovery")
    manifest = stage.read_manifest(folder)
    if not manifest:
        raise SwapError("the stage is not finished")
    plan = plan or stage.plan(folder, root)
    sha, files = manifest["sha"], manifest["files"]
    writes, deletes = rules.write_order(plan["writes"]), list(plan["deletes"])
    refused = [p for p in writes + deletes if not _inside(root, p) or (p in writes and p not in files)]
    if refused:
        raise SwapError(f"a path the swap refuses: {refused[0]!r}")

    # What to put back: every file on disk under a name the swap replaces or removes, in its own spelling.
    saved, cache = [], {}
    for path in writes + deletes:
        name, others = stage.on_disk(root, path, cache)
        saved.extend(([name] if name is not None else []) + others)
    saved = sorted(set(saved))
    record = {"root": str(root), "sha": sha, "from": _old_sha(root), "at": now, "writes": writes, "deletes": deletes,
              "saved": saved, "renames": _renames(root, writes),
              "meta": [name for name in rules.FINISH_ORDER if (root / name).is_file()]}
    name = _backup_name(root, now, record["from"])
    backup = root / BACKUPS / name
    try:
        for path in saved + record["meta"]:
            (backup / "files" / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / path, backup / "files" / path)
        next_manifest = {"sha": sha, "files": dict(sorted(files.items()))}
        _atomic(backup / NEXT_MANIFEST, json.dumps(next_manifest, sort_keys=True).encode("utf-8"))
        _atomic(backup / RECORD, json.dumps(record, sort_keys=True).encode("utf-8"))
    except OSError as error:
        shutil.rmtree(backup, ignore_errors=True)
        raise SwapError(f"the backup failed, nothing was written: {error}") from None
    record = _set_phase(root, dict(record, backup=name), "begun")

    try:
        for parent, old, new in record["renames"]:
            _retry(os.rename, root / parent / old, root / parent / new)
        for path in writes:
            data = (folder / "files" / path).read_bytes()
            if hashlib.sha256(data).hexdigest() != files[path]:
                raise SwapError(f"{path} in the stage does not match its manifest")

            def write(tmp, data=data):
                with open(tmp, "wb") as out:
                    out.write(data)
            _put(root, path, write)
            if beat:
                beat()
        for path in deletes:
            name_now, _ = stage.on_disk(root, path)
            if name_now is not None:
                _remove(root, name_now)
        record = _set_phase(root, record, "written")
    except (OSError, SwapError) as error:
        try:
            undo(root)
        except OSError:
            pass   # the journal still says "begun": the next start undoes it
        raise SwapError(f"the swap failed and was undone: {error}") from None
    finish(root)
    return {"sha": sha, "written": len(writes), "deleted": len(deletes), "backup": name}


def finish(root):
    """Complete a swap whose files are all written: .source-manifest, then .source-sha, then the journal is done and
    backups beyond the newest BACKUPS_KEPT go."""
    root = Path(root)
    record = journal(root)
    if not record or record.get("phase") != "written":
        raise SwapError("no written swap to finish")
    backup = root / BACKUPS / record["backup"]
    _atomic(root / SOURCE_MANIFEST, (backup / NEXT_MANIFEST).read_bytes())
    _atomic(root / SOURCE_SHA, record["sha"].encode("utf-8"))
    _set_phase(root, record, "done")
    base = root / BACKUPS
    for old in rules.backups_to_drop([p.name for p in base.iterdir() if p.is_dir()]):
        shutil.rmtree(base / old, ignore_errors=True)


def _put_back(root, record, backup):
    """Undo what `record` describes, from `backup`. Safe to run again after it was cut off."""
    root = Path(root)
    for path in record["writes"]:
        _remove(root, path)
    for parent, old, new in reversed(record["renames"]):
        names = stage._names(root / parent)
        if new in names and old not in names:
            _retry(os.rename, root / parent / new, root / parent / old)
    # Every written name is gone by now (on Windows in any case), so each saved one goes back under its own spelling,
    # also two that a disk which keeps case held side by side.
    for path in record["saved"] + record["meta"]:
        _put(root, path, lambda tmp, path=path: shutil.copy2(backup / "files" / path, tmp), recase=False)
    for name in rules.FINISH_ORDER:
        if name not in record["meta"]:
            _remove(root, name)


def undo(root):
    """Put back what the swap in the journal changed, whatever its phase, and mark it done."""
    root = Path(root)
    record = journal(root)
    if not record:
        return False
    _put_back(root, record, root / BACKUPS / record["backup"])
    _set_phase(root, dict(record, undone=True), "done")
    return True


def restore(root, name):
    """Put back the folder as it was before the swap that made backup `name` (a rollback after a failed start)."""
    root = Path(root)
    backup = root / BACKUPS / name
    record = _json(backup / RECORD)
    if not record or record.get("root") != str(root):
        raise SwapError(f"no backup {name!r} of this folder")
    _set_phase(root, dict(record, backup=name, restoring=True), "begun")
    _put_back(root, record, backup)
    _set_phase(root, dict(record, backup=name, undone=True), "done")
