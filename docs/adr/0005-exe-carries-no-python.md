# ADR-0005: The exe carries no Python; the first start downloads the player's own copy

- **Status:** Accepted
- **Date:** 2026-12-14
- **Decided by:** the owner, issue #65

## Context

After ADR-0002 and ADR-0003 the exe was about 29 MB, and 27 MB of that was the embedded Python 3.11 (about 11 MB)
and its packages (16 MB, mostly numpy and yt-dlp). The player's own code is half a megabyte. The owner's rule for
the exe: do not carry what an official source serves; a portable copy in the player's folder is fine.

The packages were also resolved anew on every build: the seven pinned ones at their pins, what they need at
whatever version PyPI served that day.

## Decision

- The exe payload contains no Python and no packages. The exe stays under 5 MB (CI).
- `desktop/windows/runtime-lock.json` names what the player runs on: the official embeddable Python on python.org
  and one wheel on PyPI for every package, the packages' own requirements included, each with its address, size
  and SHA-256. `build.py --lock` writes it from `runtime-requirements.txt`; a test fails when they disagree.
- Before the worker starts, the shell makes `player\runtime\python` match the lock. With nothing there it downloads
  Python and the packages and shows the progress. A file that does not match its SHA-256 is deleted and never
  unpacked. The runtime is built in `python.partial` and renamed when complete.
- The packages are installed by unpacking the wheels (`desktop/windows/runtime_packages.py`, standard library
  only). pip is not used on the listener's PC and nothing is built there.
- A Python that is already in `player\runtime\python` is kept, and the listener is asked nothing. Only packages
  whose version differs from the lock are replaced, at the exe's start or at the worker's restart after an update.
- The player never uses a Python installed on the PC, never installs one into the system, and never installs its
  packages into someone else's Python.

## Alternatives

- Keep Python in the exe: the first start works without the internet, for 27 MB in every download and update.
- Use the system Python the way ADR-0002 uses the system ffmpeg (use it, install one when missing, ask when the
  version is wrong). ffmpeg is a program with a stable command line and a 100 MB download. Python is different:
  the binary packages fit exactly one minor version; `python` on PATH is often the Microsoft Store stub; the
  listener's Python can be updated or removed at any time and take the player down with it; and the player's pinned
  packages would either change the listener's own Python or live in a venv that breaks on the same update. All
  that to save one 11 MB download.
- Bootstrap pip on the first start and `pip install -r`: more to download, unpinned requirements of the
  requirements, and package code running at install time. With the lock every PC gets the same files.
- A one-file build (PyInstaller, Nuitka): unpacks into a temp folder on every start and is bigger; rejected for
  the exe at M58.

## Consequences

- **Pros:** the exe is the shell and the player's code, about 1.5 MB instead of 111 MB; every PC runs the same
  Python and the same package files, checked by hash; adding or updating a package no longer needs a new exe.
- **Costs:** the first start needs the internet (python.org and PyPI) and about a minute, and without it the player
  cannot start that first time; the lock has to be rewritten when the requirements change; installing wheels is our
  code and covers what these packages need (no launcher scripts, no source builds). An exe built while Python was
  still inside refuses to replace itself with a download under 10 MB, so it cannot update itself straight to this
  one: it first needs an exe that checks a download by the release's size and SHA-256 (issue #68), or it is
  replaced by hand once.

## Verification

- `tests/desktop/test_runtime_packages.py` — the installer: everything from the lock on a bare Python, nothing when
  it is already there, a wrong file refused, only PyPI over https, an interrupted installation done again, another
  version replaced, no write outside site-packages; and the lock itself: it covers the pinned packages and every
  wheel fits the embedded Python on 64-bit Windows.
- `tests/desktop/test_windows_exe.py` — the build puts no Python into the payload, the lock and the installer are
  in it, the shell prepares Python before it starts the worker, CI holds the size budget, and the self-update has
  no minimum size that this exe cannot meet.
- `tests/desktop/test_updates.py` — a changed lock is installed at the worker's restart, and only into the exe's
  own Python.
- `.github/workflows/windows-exe.yml` — on a clean Windows runner the unpacked exe has no Python, a real first
  launch downloads and checks it, the second launch downloads nothing, a runtime without a marker is kept, and the
  exe is under the budget.
