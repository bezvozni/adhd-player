"""Temporary recommendation audio with OS-owned crash recovery, never a cache."""
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import stat
import tempfile

OWNER = '.recommendation-owner'
MARKER = b'ADHD Player recommendation staging v1\n'


def _root(home):
    home = Path(home).resolve()
    root = home / 'cache/audio'
    if root.resolve() != root:
        raise ValueError('Staging root redirects outside its canonical path')
    root.mkdir(parents=True, exist_ok=True)
    return root


def _plain(path):
    attributes = path.lstat()
    return not (stat.S_ISLNK(attributes.st_mode) or
                getattr(attributes, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def _lock(owner):
    import desktop
    desktop.lock_handle(owner)
    try:
        yield
    finally:
        desktop.unlock_handle(owner)


def _remove(folder, root):
    # Check the final absolute target immediately before recursive deletion.
    if folder.resolve() != folder or folder.parent != root or not _plain(folder):
        raise ValueError('Staging directory redirects outside its owner root')
    shutil.rmtree(folder)


def cleanup(home):
    """Remove only marked, unlocked recommendation folders. Preserve unknowns."""
    root = _root(home)
    removed = 0
    for folder in root.iterdir():
        if not re.fullmatch(r'recommendation-[a-z0-9_]{8}', folder.name):
            continue
        try:
            marker = folder / OWNER
            if folder.resolve() != folder or not _plain(folder) or not _plain(marker):
                continue
            with marker.open('r+b') as owner, _lock(owner):
                if owner.read(len(MARKER) + 1) != MARKER:
                    continue
            # Windows requires closing the marker before removing its directory.
            # New jobs always create a unique folder; no job reclaims this one.
            _remove(folder, root)
            removed += 1
        except (OSError, ValueError):
            continue  # Active, inaccessible, incomplete or redirected: leave intact.
    return removed


@contextmanager
def directory(home):
    root = _root(home)
    cleanup(home)
    folder = Path(tempfile.mkdtemp(prefix='recommendation-', dir=root))
    try:
        with (folder / OWNER).open('x+b') as owner:
            # Lock before publishing the complete marker, including on Windows.
            owner.write(b'?')
            owner.flush()
            with _lock(owner):
                owner.seek(0)
                owner.write(MARKER)
                owner.flush()
                yield folder
    finally:
        _remove(folder, root)
