# Live tests of the exe

The exe's own functions on a real Windows desktop: the player keys (left Ctrl louder, right Ctrl next track, hold
to pause or lower the volume, both to reassign), the Windows volume read and set by the player's code, and the
worker the exe starts answering about the volume and passing key presses to the page. They press global keys and
move the Windows volume, so they run only on a CI Windows machine, never on a PC where somebody listens
([ADR-0007](../../docs/adr/0007-exe-live-tests-on-a-windows-runner.md)). Elsewhere they are skipped.

| File | What it checks |
|---|---|
| `test_keys_live.py` | `keys.py` from the exe's folder, real key presses, the mouse wheel and a mouse button, a stand-in worker that records the commands and answers as a worker with or without the volume module, the keys' corner label |
| `test_keys_admin_live.py` | the keys over a window of a program started as administrator, without and with the helper of [ADR-0008](../../docs/adr/0008-keys-over-administrator-windows.md); the keys run without administrator rights there. It also writes to the job log whether an ordinary program reads held keys and mouse buttons while such a window is in front |
| `front_window.py` | the window those tests put in front |
| `key_state_probe.py` | reads held keys and mouse buttons through `GetAsyncKeyState` as an ordinary program, for that measurement |
| `test_volume_live.py` | `desktop/windows/volume.py` on the bundled pycaw; the exe's worker: `/api/volume`, `/api/volume-wait`, a key press reaching the page |
| `live.py` | the guard `ONLY_ON_CI`, key presses (SendInput), the stand-in worker, the bundled Python |
| `volume_probe.py` | step by step registration for Windows' volume change events; the volume test runs it when the wait did not wake |
| `run.py` | runs them, retries a failure twice, writes `exe-report.json` and the summary, and prints every error in full to the job log |
| `findings.py` | turns a report into issues labelled `exe-finding` |
| `test_findings.py` | the guard, the retries and the issue rules, offline (runs everywhere) |

## Where they run

`.github/workflows/exe-live.yml` (check **Exe**): on a pull request that touches `desktop/`, the worker's volume
and key paths or this folder, on a push to `main`, and four times a day. It builds the exe, installs a virtual sound
card, unpacks the exe and runs

    python -B -m tests.exe.run --report exe-report.json [names ...]

with `ADHD_EXE_DIR` (the unpacked exe) and `ADHD_EXE_LIVE=1`. To repeat one test or class there: Actions, **Exe**,
Run workflow, and give its name, e.g. `tests.exe.test_keys_live.PlayerKeys.test_a_tap_on_right_ctrl_is_next_track`.

## Findings

A test that fails runs twice more on its own. Failing every time, it is a finding and fails the run; passing on a
retry, it is unsteady and only reported. When a scheduled run or a push to `main` has findings, the **Findings**
job opens an issue for each new one (five a run at most), labelled `exe-finding` and `agent-ready` so the task
loop takes it to a pull request. A known finding gets a comment on its open issue when its error changed or a day
has passed, not on every run. An issue closed as not planned or as a duplicate keeps its finding quiet; one closed
as fixed that fails again gets a new issue naming it. A run that broke (no report, no test ran, tests skipped on the
runner) is a finding of its own, keyed `run`. The hidden line `<!-- exe-finding: <test> -->` ties an issue to its
test. A fix makes the test pass, or, if the test is wrong, changes the test and says why.

A finding that is known and not fixed yet can be marked in its test with `@unittest.expectedFailure` and a comment
naming its issue: the run then counts it as a known finding, and fails as soon as the test passes, so the fix has to
remove the mark.

## Adding a test

Put it in a `test_*_live.py` here, in a class with `@live.ONLY_ON_CI`. Take keys, the volume and the worker from
`live.py`. A test must leave the keys file and the player's processes as it found them; `live.stop_player()` ends
everything the unpacked exe started.
