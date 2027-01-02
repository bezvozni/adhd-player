# ADR-0011: One owner of every update

- **Status:** Proposed
- **Date:** 2026-12-31
- **Decided by:** the owner asked on 2026-12-31 for one module that owns all updates, approved the plan in
  [#330](https://github.com/bezvozni/adhd-player/issues/330) (its English text is the binding copy), and decided its
  moments: all three automatic switches on, a worker or exe update applies at the player's start or in a quiet minute
  and never mid-track or at a track change, the player always starts on the newest version, a staged update is
  applied at exit, and updates live only in the tray's right-click menu. The design is the agent's, in the pull
  request of [#412](https://github.com/bezvozni/adhd-player/issues/412)

## Context

Three pieces update the player today, each with its own idea of a safe moment: `updates.py` writes the code and
restarts the worker, every open page swaps its own blocks in place and reloads on a changed live host, and the exe
swaps itself from a release when the worker's `boundary_at` moves. The rules for when each may happen live in timers,
flags and comments spread over those three, and the owner kept hearing the result: a restart at a track change cut a
track that was still sounding (#318), an exe swap waited for track boundaries the worker no longer reported (#368), an
exe-only commit restarted the worker (#393), a failed helper start froze the updater (#386). Stages 1 and 2 of the
plan fixed those in place (#365 to #409). The rest of the plan (staging ahead, exact writes with a journal, recovery
before the worker starts, the restart as one transaction with rollback, the exe's grant, the listener's pause) adds
more rules, and spread over three places they would break the way the volume rules broke before ADR-0009.

## Decision

- The update module, the package `updater/`, owns every update decision: the page in place, a page reload for a
  live-host change, a worker swap with restart, a runtime package install, and the permission for an exe swap.
- Its rules live in one place, `updater/rules.py`: pure functions with no I/O, no clock, no threads and no randomness,
  numbered as the plan's rules in their docstrings (U1, U2/U2a, U3, U5-U8, U11-U15, U17-U21, U24, and U25 for the
  listener's aggressive updates, #444; the others are duties of the adapters, tested in their own steps). Each rule
  has a pinned test, invariant walks check them from the plan alone, and a mutation gate checks that breaking any one
  of them fails a test. A new update rule goes into `updater/rules.py` with its tests, not into `updates.py`, the
  page, the exe or `keys.py`.
- The adapters do the I/O around the rules (the plan's `source.py`, `stage.py`, `swap.py`, `recover.py`, `helper.py`,
  `hooks.py` and `owner.py`). `updates.py` stays at its path as the facade, because installed exes, the restart
  helper and old workers start it by path; `updates.py restart <pid>` keeps working forever.
- Until the switch (step 19 of the plan) `updates.py` keeps deciding with its own `classify` and moments, which the
  rules module repeats, and the player imports `updater` only for `music.py`'s first lines, which recover a half-done
  swap as a worker starts (step 13), one start at a time and waiting while a writer beats its heartbeat; nothing
  writes a swap journal before the switch, so they do nothing until then. At the switch `updater/owner.py` takes
  over, the HTTP handlers only read and enqueue, and this ADR becomes Accepted with `tests/updater/test_one_owner.py`,
  which fails when anything outside `updater/` and `updates.py` writes the code tree or `.source-sha`.
- Forbidden after the switch: a second place that decides when an update applies, and any writer of the code tree
  outside the module (exceptions: a first install by `Payload.cs`, and `git merge --ff-only` in a checkout).

## Alternatives

- **Keep the rules in `updates.py`.** It already holds them in timers and module-level state that threads share, so a
  rule can only be tested by driving threads and mocking the clock, and the review rounds of #386 to #402 kept finding
  edge cases that way. Pure functions with times as arguments test every edge in microseconds.
- **Let the exe decide its own swap.** An installed exe keeps its copy of the shell for months, so a rule baked into
  it cannot be fixed by a merge; the worker can always grant or refuse, and an old exe still gets its `boundary_at`.
- **One package `updates/`.** It would shadow `updates.py`, which installed exes run by path.

## Consequences

- **Pros:** every update rule is one function with an exact test that runs offline in milliseconds; a broken rule
  fails a test, not the listener's music; the later steps change adapters against rules that are already pinned.
- **Costs:** until the switch the rules exist twice (in `updates.py` as it runs and in `updater/rules.py` as it will
  run), and a change to a moment there has to be made in both. A change to the rules is worker Python, so it reaches
  the live player only with a worker restart.

## Verification

- `tests/updater/test_rules.py` — an exact example for every rule of `updater/rules.py` at its edges: quiet, the boot
  moment, the pause moment, the classes of a change, page order, exact writes and KEEP, health and rollback,
  quarantine, recovery, busy limits, back-off, `boundary_at`, the exe's grant and dead swap, `start_paused`, restart
  spacing and no starvation, and that the module imports nothing but `re`.
- `tests/updater/test_rules_invariants.py` — seeded random walks written from the plan alone, checked against a model
  of the history: quiet never follows recent sound, keys, an open hold or a sleep and comes once they are gone;
  `boundary_at` never decreases and moves only in a pause; a slow worker is never rolled back and only a crash
  quarantines; a waiting exe is never starved; an update never writes or deletes what it did not bring.
- `tests/updater/test_mutations.py` — more than 90 single-rule mutations of `updater/rules.py`, each of which must
  fail an assertion in one of the two suites above, while the unmutated module passes them all.
- `tests/updater/test_swap.py` — the swap writes only changed bytes, ui/ and app/ first and player.html last, each
  checked against the stage manifest; deletes only what the previous update brought; never touches KEEP or leaves the
  folder; keeps a backup of what it replaces and the newest three of them; writes `.source-manifest` and then
  `.source-sha` last; a swap cut off at any point is undone or finished from its journal, with `.source-sha`'s own
  modification time back; and a name the disk holds in another case takes the commit's spelling.
- `tests/updater/test_boot.py` — a worker start finishes or undoes a half-done swap before the player loads (run in
  a child Python on `music.py`'s own first lines), one start at a time, waits for a writer that beats its heartbeat
  and never raises; `boot()` swaps the newest
  main in before the worker starts only with `auto_core` on and never in a checkout, starts on what it has offline,
  and leaves a package change to the restart helper.
- `tests/updater/test_helper.py` — the restart helper's transaction (step 14): a checkout, a broken stage or a
  quarantined commit (until the file state/update-now appears) is refused before the old worker is told to go; it
  beats and names the old worker's pid before that worker exits, writes the stage only once the old worker has exited
  and while it holds the worker lock, finishes or undoes a half swap first and undoes a failed one, and calls the new
  worker healthy only when it answers as a new process with the new commit for two minutes on the monotonic clock. A
  crash, a traceback before its first answer (not a thread's) or no answer in time puts the previous version back,
  and only a crash quarantines. Whatever fails, a worker is started unless one of this folder answers, and never while
  a swap is left pending under the helper's heartbeat. The old worker exits only after its own helper's heartbeat.
- `tests/desktop/test_page_reports.py` — a page's pause and buffer report (step 15) reaches the worker with its polls,
  events and goodbye; a bad value is dropped and the page still polls; a page that never reported blocks a pause
  moment; `updates.pause_moment` and `updates.start_paused` give what `rules.pause_moment` and `rules.start_paused`
  give, and nothing starts paused before the module swaps in a pause. A page's start=1 ask is answered at once.
- `tests/page/test_player.cjs` (`testPageReportsPauseAndBuffer`, `testStartsPausedOnlyWhenTold`) — the player's page
  reports with every poll and its goodbye, never from a guest or preview page, and a stall is no pause; a page left in
  the listener's pause asks as it opens without holding the start, and only `start_paused: true` pauses it (step 16).
- `tests/updater/test_rules_match_updates.py` — until the switch, `updates.py` and the rules share their limits and
  classes, and no production file imports `updater` but `music.py`'s recovery at a worker start and the helper's
  transaction in `updates.py _restart_staged`.
