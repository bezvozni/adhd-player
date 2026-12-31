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
| `test_volume_live.py` | `desktop/windows/volume.py` on the bundled pycaw: the old functions, and the `Endpoint` (its thread's apartment, own and foreign change events, compare-and-set, the sound card's range and increment); the exe's worker: `/api/volume`, `/api/volume-wait`, a key press reaching the page |
| `test_volume_e2e_live.py` | the volume rules end to end (#283): the exe's worker and keys at the listener's integrity level, the real page playing tones in the runner's Edge, real key presses, the mouse wheel and hand-made Windows changes, and what is heard read from Windows and the browser, not from the player. Each case, and the whole of it, is checked at every change of Windows and of the gain; the listener's level is read from the worker's volume owner (`GET /api/volume/state`, #285). Case i swaps the page's code in place right after a raise by hand. No case is marked `live.known`: the marks of #285 (a2, d2, e) came off with the volume owner, and those of #286 (b, c, h1, h2) with the keys that only send commands and start a hold at 500 ms |
| `test_update_restart_live.py` | a worker restart after an update (#406): the worker's own `updates.restart_worker()` starts the restart helper in the exe's folder, the old worker ends as its exit would, and a new worker from the same folder must answer; the helper's log and the update history (`cache/update/history.jsonl`, #401) must record the exit, the helper's success and the new worker serving |
| `e2e.py` | the end-to-end test's harness and why it is built so: Edge over the DevTools protocol, the tones it answers for the worker, the readers of Windows and the page (every change of an audio element's volume, on the page's clock, linked to the test's at every read), the listener's level read as often as the page, what was heard at every change, and how late Windows calls the observer, and `swap_page`, which changes the player.html the worker serves so that the page's live host swaps its code in place as an update does; writes the player's `cache/e2e.log` (each case's readings), `cache/e2e-windows.log` and `cache/e2e-sessions.log` |
| `volume_observer.py` | Windows' own volume change events as JSON lines, with whether the change came without an event context, and the changes its 0.2 s re-read saw (each reading taken twice and kept only when both agree, so a set between its calls never pairs the old dB with the new scalar); and, in a second process so that it never delays the events, the audio sessions on the endpoint. Runs on the bundled Python for the end-to-end test. Its `clock()` is the precise wall clock that the harness uses too |
| `test_e2e.py` | the parts of the end-to-end harness that need no Windows, offline (runs everywhere), the observer with a stand-in pycaw, and the injected page script under Node when Node is there |
| `live.py` | the guard `ONLY_ON_CI`, the mark `known`, key presses (SendInput), the stand-in worker, the bundled Python |
| `volume_probe.py` | step by step registration for Windows' volume change events; the volume test runs it when the wait did not wake |
| `run.py` | runs them, retries a failure twice, writes `exe-report.json` and the summary, and prints every error in full to the job log |
| `findings.py` | turns a report into issues labelled `exe-finding` |
| `test_findings.py` | the guard, the retries, the known marks and the issue rules, offline (runs everywhere) |

## Where they run

`.github/workflows/exe-live.yml` (check **Exe**): on a pull request that touches `desktop/`, the worker's volume
and key paths (`volume/` among them), `updates.py`, `player.html` or this folder, on a push to `main`, and four times a day. It
builds the exe, installs a virtual sound card, unpacks the exe and runs

    python -B -m tests.exe.run --report exe-report.json [names ...]

with `ADHD_EXE_DIR` (the unpacked exe) and `ADHD_EXE_LIVE=1`. To repeat one test or class there: Actions, **Exe**,
Run workflow, and give its name, e.g. `tests.exe.test_keys_live.PlayerKeys.test_a_tap_on_right_ctrl_is_next_track`.

The end-to-end volume test also needs the runner's Edge (it ships with the Windows image) and websocket-client in the
runner's Python, which the workflow installs at the exe's pinned version. Before the player starts, the class sets the
Windows volume ten times itself and measures how late Windows calls the observer; the failure messages give the worst
delay on their `Clocks:` line. The class fails when Windows reported fewer than eight of those ten sets, and a check
fails when one measured delay is too long for the timeline to order (`e2e.CALLBACK_MOST_S`), with the case so far
and a note of the error in `cache/e2e.log`. Before its cases, the class checks the runner once: a page in Edge
sounds, the worker names it the active page, and Windows lists an active msedge.exe audio session on the observed
endpoint; a runner that fails this fails the class, not every case. Each case opens Edge with a fresh profile and takes about 10-45 s;
the whole class about four minutes. Before Edge opens the page, the worker serves it to the test, and while Edge
navigates the test asks the worker for the page every second, trying again when a request gets no answer. Each of
the two may take `e2e.PAGE_SLOW_S` (10 s). A worker that serves the page to the test before the navigation only after
more than that, or only after a try that got no page (it had answered `/api/ping` just before), fails the case naming
the worker, and Edge is not asked to open the page. A navigation slower than that fails and names the side that held
it: the worker, when one of those requests took more than `e2e.LOOK_SLOW_S` (1 s) to get the page or any of its tries
got no page, or else the browser. The test waits up to `e2e.PAGE_LOAD_S` for either only to learn how long it took.
A worker that answers the page's address with anything but the page fails at once. Once the volume owner of #285
answers `/api/volume/state`, a case begins only when that state says it leads the case's page and hears it (`lead`,
`leadPid`, `audible`); its level alone may be the one it kept from the last case's page. Only then does the case wait
for the level the owner has for that page, which a page with no stored level gets a tick after the lead, at the first
look. Each case's `page` line in `cache/e2e.log`, and the class check's, says how long the two took, how many of the
test's requests failed or were slow, the first failure and the side; it is saved even when setUp fails, and when
DevTools fails during the navigation. When a case fails, its readings are in the player's `cache/e2e.log`, Windows' own
events in `cache/e2e-windows.log` and the audio sessions in `cache/e2e-sessions.log`, all in the run's artifact and at
the end of the job log, which also lists every case's page, whole-case and return lines from `cache/e2e.log`.

## Findings

A test that fails runs twice more on its own. Failing every time, it is a finding and fails the run; passing on a
retry, it is unsteady and only reported. When a scheduled run or a push to `main` has findings, the **Findings**
job opens an issue for each new one (five a run at most), labelled `exe-finding` and `agent-ready` so the task
loop takes it to a pull request. A known finding gets a comment on its open issue when its error changed or a day
has passed, not on every run. An issue closed as not planned or as a duplicate keeps its finding quiet; one closed
as fixed that fails again gets a new issue naming it. A run that broke (no report, no test ran, tests skipped on the
runner) is a finding of its own, keyed `run`. The hidden line `<!-- exe-finding: <test> -->` ties an issue to its
test. A fix makes the test pass, or, if the test is wrong, changes the test and says why.

A finding that is known and not fixed yet is marked in its test with `@live.known(<issue>, "<words of its rule>")`,
and a comment says why. Only a failed assertion whose message carries those words counts as the known finding; any
other failure of the case (a precondition, the harness, a timeout) is an error, so a broken runner never passes for
the known bug. A marked case that fails otherwise and then on its rule in a retry is unsteady. A marked case that
passes, even once, fails the run with a message to remove the mark: either its fix has landed, or it can pass by
chance and needs a fix itself. The job log prints every known finding in full, so what its rule measured stays
visible.

## Adding a test

Put it in a `test_*_live.py` here, in a class with `@live.ONLY_ON_CI`. Take keys, the volume and the worker from
`live.py`. Start the exe inside `live.no_install()`, so that its worker installs nothing on the runner: an
installation outlives its worker and changes the runner under the later tests and their retries. A test must leave
the keys file and the player's processes as it found them; `live.stop_player()` ends everything the unpacked exe
started.
