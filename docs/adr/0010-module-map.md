# ADR-0010: The module map

- **Status:** Accepted
- **Date:** 2026-12-31
- **Decided by:** the owner asked on 2026-12-29 to split the player into modules (playback, keys, interface,
  algorithms, integrations and so on) and approved the plan, 14 modules in eight stages, on 2026-12-31
  ([#14](https://github.com/bezvozni/adhd-player/issues/14#issuecomment-8242877691)); the map's details and the
  rules for moving code are the agents' design, in that plan and in
  [#332](https://github.com/bezvozni/adhd-player/issues/332)

## Context

The player grew file by file. In December 2026, 21 kinds of shared state had no single owner: the Windows volume was
moved by the keys and by every open window, the queue was decided in `player.py` and again in the page, and `music.py`
held the database, the selection verdict, the YouTube Music session and the command line. Each fix in one place broke
another. The owner's two principles for the split (2026-12-29): the window is only an indicator, and the listener
controls the player with the two keys and settings files; design is not moved into the settings.

Moving code is risky here in ways that are not visible in the code itself. Installed exes, the autostart entry and a
worker that has just updated start some files by their path. Old pages talk to new workers and new pages to old
workers during an update. `music.py` runs as `__main__` and becomes `music` only in `main()`.

## Decision

**The modules.** The player has 14 modules, and each piece of shared state has one owner. The list, with what each
module does, is `MODULES` in `tests/repo/module_map.py`; which module each production Python file belongs to today
is `HOME` there, and the files that still hold parts of other modules are `MIXED`:

| Module | Alone owns |
|---|---|
| keys | the keys process, its hint in the corner of the screen, its own keys file in `state/hotkeys/` |
| settings | reading the settings files; what a setting means belongs to its module |
| volume | the Windows volume, the player's gain, the listener's level, the `volume_changes` table (ADR-0009) |
| playback | the window's audio elements, the current track, serving the audio bytes |
| queue | which track comes next, rule H1, the reserve, guest mode; the `play_queue`, `queue_policy`, `queue_transitions` and `exploratory_starts` tables |
| algorithms | ranking and learning, the selection verdict; `arm`, `bet_forecast`, `intro_exposure`, `jev_mood` |
| audio_analysis | decoding and measuring sound; the `intro_*` and `audio_features` tables |
| integrations | the outside services as APIs, sign-ins, tokens and cookies, candidate sources, `feed_state`, `tracks.yt_twin` |
| audio_files | downloading, checking, caching and keeping recordings: `cache/audio/`, `library/`, the archive |
| data | the SQLite schema, connections and `music._lock`, writes to shared tables (`pool`, `tracks`, `plays`), data scopes |
| core | the worker only: background jobs, HTTP routes, the registry of open windows (which one is active), port 8791 and `cache/worker.lock`, paths, the log |
| interface | only shows; owns the layout and the status line; decides and sends nothing; has no Python |
| shell | the exe, its window, frame and tray, autostart, starting and watching the worker, updates of the code and the exe, the OS adapter in `desktop/` |
| diagnostics | collects numbers for the `?dev` panel and the tray; writes nothing |

The developer tools (`project_board.py`, `jev_tasks.py`, `selection/bench.py`, `desktop/windows/exe/build.py`) are
not part of the player, and nothing in the player imports them.

**How modules talk.** `ALLOWED` in `tests/repo/module_map.py` says which module may import which. Everyone may use
data, settings and core's helpers; core routes to every module; the keys send commands to core and never touch the
Windows volume, and reach the exe only through the named events `KEYS_TO_SHELL_EVENTS`; the interface reads state and
sends nothing. The plan left three links as inferences, and this ADR confirms them:

- playback may import audio_files: the bytes it serves are recordings that audio_files keep;
- algorithms may import audio_analysis: the measures audio_analysis owns are the evidence the ranking and the verdict
  read;
- audio_analysis may import audio_files: it decodes the recordings that audio_files keep, with their ffmpeg.

Imports that break `ALLOWED` today are listed in `KNOWN_CROSSINGS`, and that list only shrinks. The four crossings
into the OS adapter (`desktop/__init__.py`: process flags, file locks, installed programs, the sign-in browser, from
data, audio_analysis, audio_files and integrations) stay listed: whether the adapter becomes a service every module
may use, or each call moves into its owner, is decided at stage 7 (shell and updates), when the other modules' splits
have shown which calls remain. Allowing all of shell now would also allow imports of `updates.py`.

**Rules for moving code.** Every agent who moves code follows them; the plan in #14 carries them step by step.

1. Files that installed exes, the autostart entry or a worker after an update start by path stay at that path:
   `music.py`, `updates.py`, `desktop/windows/hotkeys/keys.py`, `desktop/windows/volume.py`,
   `desktop/windows/runtime_packages.py`, `desktop/windows/runtime-lock.json` (`FROZEN` in
   `tests/repo/test_launch_paths.py`, which says why for each).
2. One move per pull request, and a move changes no behaviour unless the owner said yes to that step (the approval
   on #14). The moved module leaves a stub at its old place that aliases the new module in `sys.modules`: an update
   of the exe's folder does not delete files, a git checkout does, and old code imports the old name in both. An old
   name is never reused for something else, and no package is called `queue`.
3. A module that `music.py` loads at start never imports `music` at its own load time: it would load `music.py` a
   second time, with a second database lock. Paths and the port will live in one small module without imports from
   the player (#337), and a `music.py` facade follows the same rule.
4. Every change to the contract between the window and the worker works both ways, because a new page talks to an
   old worker and an old page to a new one during an update. The routes, commands and answer keys that the exe, the
   keys and the page rely on are pinned in `tests/repo/test_worker_contracts.py`; a moved handler changes its `ROUTES`
   entry on purpose.
5. The state handover keys between page versions, `adhd-player.volume-flow`, the named objects `Local\ADHDPlayerKeys`,
   `Local\ADHDPlayerPeek`, `Local\ADHDPlayerUnpeek` and the keys file's path are never renamed: built exes and old
   pages know them, and a lost volume store would make the music louder (H3).
6. A move updates in the same pull request the CI path filters (`tests/repo/test_ci_paths.py`), `data_scopes.py` for
   each table, the module map, mock targets in the tests, and the docs that name the files.
7. A new production Python file gets a `HOME` line in the module map in the same pull request.

## Alternatives

- **The owner's five modules only** (playback, keys, interface, algorithms, integrations). The Windows volume, the
  queue's rule H1, the database lock and the worker's routes would still have no owner, and those were where the
  breaks came from.
- **A rewrite into a new layout at once.** Rejected on 2026-12-08 (no big-bang rewrite), and it would break the
  installed exes that start files by path.
- **The module map as a document only.** A map nobody checks drifts on the next file; the map is data that
  `tests/repo/test_module_boundaries.py` checks on every pull request.

## Consequences

- **Pros:** an agent adding code knows which module it belongs to and what that module may import; a new crossing,
  a moved launch path, a dropped route or command and a second `music` fail a test instead of the listener's evening.
- **Costs:** stubs stay at old places for as long as installed exes may import them; some links (the OS adapter, the
  `KNOWN_CROSSINGS`) stay as recorded exceptions until their stage; the module-level import check allows any file of
  an allowed module, so a file-level boundary needs its own test.
- **Checked by the reviewer, not by a test:** rule 2 (one move, no behaviour change, the stub); of rule 5, only
  `Local\ADHDPlayerKeys` and the keys file's path (the peek events are pinned by
  `tests/repo/test_module_boundaries.py`, the volume store key and the handover fields an older page adopts by
  `tests/page/test_player.cjs`); and the mocks and docs of rule 6. The music test does not follow a function that
  the module defines and calls at load time.

## Verification

- `tests/repo/test_module_boundaries.py` — every production file has a module; imports follow `ALLOWED` or a listed
  crossing, and a gone crossing must be deleted; UI blocks call no new worker paths; the keys reach the exe only by
  the named events.
- `tests/repo/test_launch_paths.py` — every path an exe, the autostart or a restart starts is a tracked file, and the
  `FROZEN` files stay.
- `tests/repo/test_worker_contracts.py` — the routes and their handlers, what the exe, the keys and the page send and
  read, and the commands.
- `tests/repo/test_ci_paths.py` — the exe workflows' path filters cover what the exe packs and runs.
- `tests/repo/test_music_load_imports.py` — no module that `music.py` loads at start imports `music` at load time.
