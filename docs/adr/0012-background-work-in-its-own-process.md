# ADR-0012: Background work runs in its own process

- **Status:** Proposed
- **Date:** 2026-12-31
- **Decided by:** the owner on 2026-12-31: playback is the foundation and must never break, and starts and skips
  still do not work as wanted, "a separate module" ([#370](https://github.com/bezvozni/adhd-player/issues/370),
  [#434](https://github.com/bezvozni/adhd-player/issues/434)); the design is the agent's, in the pull requests of
  #370

## Context

The worker is one Python process. Its HTTP thread answers the page and the keys, and in the same interpreter run the
source collection (`sources.maintain`, with thread pools), the recommendation archive (up to 24 download threads),
the catalogue, the mood tagger, the intro upgrade, the upkeep pass, the style model and every full selection
(1-25 s of Python per `/api/next`). Python runs one thread at a time (the GIL). The HTTP thread waits for its turn
after every system call, so its answers wait for everybody else.

The live log of 2026-12-31 shows what the listener gets from it:

- the skip key's command answered in 0.8-3.4 s (`keys.log`), while the old track plays on;
- `/api/stats` in 1-3 s during every selection;
- the first track after the player opened waited 14 s, 11.4 s of it for a read of a few rows right after the worker
  started (fixed by reading less, #428).

A synthetic measure in one process (#429) reproduces it: with 16 busy threads a trivial answer takes 634 ms at the
median and 2.5 s at worst. A 1 ms switch interval cuts that about five times on Linux (#429, with a fine timer on
Windows), but cannot make it go away: every busy thread still takes its turn before the server.

## Decision

- **Two processes.** The worker keeps everything the music needs at once: the HTTP server, the page bus, the volume
  owner, the keys watch, the page's events, the quick answers (the committed view and the remembered options) and
  the audio. A second process, the **background process** (`music.py background`), runs the jobs that only prepare:
  the sources, the recommendation archive, the catalogue, the mood tagger, the intro upgrade, the upkeep pass and the
  style model.
- **The worker starts and owns it.** It starts the background process after its server opens, restarts it when it
  dies, and the background process ends when the worker's lock is gone. Only one exists (a lock of its own).
- **One writer at a time, across both.** `music._lock` stays the one write lock and becomes a process lock as well:
  a thread lock plus an OS lock on `cache/write.lock` (through the desktop adapter). Every write keeps its current
  hold; a reader never takes it (WAL snapshots, as today).
- **Little crosses between them, and only through the database, small files or the worker's own routes.** The
  background process asks the worker whether a page is open (bulk work yields to listening, as today); the worker's
  wakes for the sources and the mood tagger become a stamp file the background process watches; status the page
  shows comes from the database or a file, never from the other process's memory.
- **Step two, separately:** the full selection moves into a long-lived selector process that the worker asks, with
  the page's recent and started tracks in the request. The worker then runs no Python work longer than a database
  read on any request.
- **Forbidden:** a new background job, thread pool or loop in the worker's process; a background module reading the
  worker's memory (`page_bus`, `server`, `player` globals) or the other way round; a write outside `music._lock`.

## Alternatives

- **Only the 1 ms switch interval (#429):** kept, and it helps, but the answer still waits for every busy thread;
  with the archive's 24 download threads that is still hundreds of milliseconds.
- **Fewer background threads in one process:** slows the preparation the queue depends on, and every new job brings
  the waits back.
- **Threads in C or `asyncio`:** the jobs are Python (parsing, scoring), so they would still hold the GIL.
- **A server outside Python (for example in the exe):** the routes, the page bus and the volume owner are Python and
  pinned by `tests/repo/test_worker_contracts.py`; moving them is a rewrite, which AGENTS.md section 7 rules out.
- **Python 3.13 without the GIL:** the exe ships 3.11 (ADR-0005); the free-threaded build is experimental and many
  of the packages are not ready for it.

## Consequences

- **Pros:** the worker's answers no longer wait for preparation or, after step two, for selection; a crash in a
  background job cannot take the server down; the background process can be restarted alone.
- **Costs:** two processes to start, watch and update together (`updates.py` restarts both); a cross-process lock
  whose holder can die (the OS releases it with the process); about 100-200 MB more memory for the second
  interpreter; the in-memory hand-offs listed above become files or routes, each with a test.

## Verification

- `tests/desktop/test_answers_while_busy.py` — the worker's HTTP thread answers in under 150 ms at the median while
  eight Python threads compute (#429); step one adds a test that the worker's process runs none of the background
  jobs and that the write lock excludes across processes, and this ADR becomes Accepted with it.
- `tests/repo/test_worker_contracts.py` — the routes the page, the keys and the exe rely on stay in the worker.
