# ADR-0007: The exe's own functions are tested live, on a CI Windows machine only

- **Status:** Accepted
- **Date:** 2026-12-15
- **Decided by:** the owner asked for tests that keep running against the exe's functions (volume, keys) and turn
  a failure that repeats into an issue; issue in the pull request that adds this record

## Context

The player keys, the Windows volume and the worker's volume API had tests only of their logic, with fakes:
`tests/desktop/test_keys.py` drives the key logic with made-up events, `tests/desktop/test_windows_volume.py` uses a
fake pycaw. The exe's CI smoke test starts the keys but presses nothing. Nothing checked that a key pressed on
Windows reaches the player, that holding a key moves the real Windows volume, or that the worker sees a volume
change when Windows reports it. Those are the paths the listener uses all day.

Testing them means pressing global keys and moving the Windows volume. On a PC where somebody listens, a test
press of right Ctrl skips their track, a held right Ctrl pauses it, and a held left Ctrl turns their volume down.

## Decision

- The live tests are `tests/exe/test_*_live.py`. They drive the exe built from the commit under test: its
  bundled Python and pycaw, `keys.py` listening through Raw Input, and the worker the exe starts.
- Keys are pressed with SendInput, as a keyboard would; the volume is read and set with the player's own
  `desktop/windows/volume.py`. Key tests talk to a stand-in worker that records commands, so a slow worker cannot
  fail a key test; one test goes through the real exe and worker end to end.
- Every live test class carries `@live.ONLY_ON_CI`: it runs only on Windows, under GitHub Actions, with
  `ADHD_EXE_LIVE=1`. Everywhere else it is skipped, including the owner's PC. On the CI machine a skipped live
  test fails the run.
- `.github/workflows/exe-live.yml` runs them on a GitHub Windows runner with a virtual sound card, on pull requests
  that touch the exe's code, on pushes to `main` and on a schedule.
- A failed test runs twice more on its own (`tests/exe/run.py`). Failing every time makes it a finding; passing on
  a retry makes it unsteady, which is reported and fails nothing. A scheduled run or a push to `main` with a
  finding opens an issue labelled `exe-finding`, or comments on the open one at most once a day unless the error
  changed (`tests/exe/findings.py`).

## Alternatives

- Running them on the owner's PC: the only machine with the listener's real sound card and keyboard, and the one
  where they would skip, pause and quieten the music. Rejected.
- A Windows virtual machine of our own: more control (a real audio driver), but somebody has to keep it running;
  the GitHub runner is free for this public repository and already builds the exe.
- UI automation libraries (pywinauto, WinAppDriver) for the key presses: the tests need exact left and right Ctrl
  with the extended-key flag that `keys.py` reads, which is a dozen lines of SendInput; the libraries add a
  dependency and hide that flag.

## Consequences

- **Pros:** a change that breaks a key or the volume on Windows fails its pull request; a regression on `main`
  becomes an issue without anybody watching the schedule.
- **Costs:** about ten minutes of a Windows runner per run; a virtual sound card is not the listener's device, so
  device-specific trouble (a USB headset, a device switch) stays untested; the live tests can only be debugged
  through CI runs.

## Verification

- `tests/exe/test_findings.py` — every live test class is skipped off a CI Windows machine, the guard needs
  Windows, GitHub Actions and the switch, the workflow runs them on Windows and files findings, and the retry and
  issue rules hold.
- `.github/workflows/exe-live.yml` — the live tests on pull requests, `main` and the schedule.
