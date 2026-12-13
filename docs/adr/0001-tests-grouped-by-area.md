# ADR-0001: Every test lives in tests/<area>/

- **Status:** Accepted
- **Date:** 2026-12-13
- **Decided by:** the owner, issue #52 (same layout as the owner's google-trends and fl-curiosity repositories)

## Context

All Python tests and the node test of the page sat in the repository root next to the code, each finding the
repository and its `cache/` through its own `__file__`. CI and contributors had to create `cache/` first, and
`unittest discover` from the root also imported the product packages while looking for tests.

## Decision

- Every test is `tests/<area>/test_*.py` (or `test_*.cjs` for node), and every test folder is a package with an
  `__init__.py`. The areas and where a new test goes are listed in `tests/README.md`.
- Paths come from `tests/paths.py` (`ROOT`, `CACHE`). Importing the `tests` package creates `cache/`.
- CI runs `python -B -m unittest discover -s tests -t . -p "test_*.py"` and every node test script by path.
- Exception: `.github/scripts/` keeps the carousel CI templates and their test byte-identical to the source
  repository; CI runs that test separately.
- `tests/` is never part of the exe payload and a change in it never restarts the running player.

## Alternatives

- pytest with a `src/` layout, as in fl-curiosity: every test is `unittest`, so the standard library runner keeps
  the dependencies as they are; pytest can still run the same folder.
- Keeping tests in the root: a file in the wrong place silently stops running once CI discovers only `tests/`.

## Consequences

- **Pros:** one command runs everything; the root holds only the player; a new test has an obvious place.
- **Costs:** test module names are longer (`tests.queue.test_play_queue`); a pull request that still adds a test in
  the root fails until the file is moved.

## Verification

- `tests/repo/test_layout.py` — no test outside `tests/`, every test folder is a package, CI runs the folder and the
  node scripts.
- `tests/desktop/test_windows_exe.py` — the exe payload leaves `tests/` out.
- `tests/desktop/test_updates.py` — a change under `tests/` does not restart the player.
- `.github/workflows/tests.yml` — the discover command.
