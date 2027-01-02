# ADHD Player: functional specification (as of 2026-12-08, carried into the public snapshot)

This document lists what the player does today, module by module, so it can be rebuilt or refactored module by
module without losing behaviour. Every rule names where it lives: the code (`file`), the test that fails when it
breaks (`test_x.py::name` or `test_player.cjs`), and the doc that explains it. Where code, docs and the owner's
rules disagree, the item is listed under **Gaps** in its section and again in [section 17](#17-open-gaps-and-contradictions).

How to read it:

- **Rule** is behaviour the owner asked for and that must survive any rewrite.
- **Behaviour** is what the code does today. It may be incidental. A rewrite may change it only on purpose.
- The recommendation logic is being changed in parallel (draft PRs #40, #41, #43, #44, #45).
  Section 6 describes it **as it is on main** and makes no proposals.
- The tests are the executable form of this spec: 438 Python tests in `test_*.py` and about 117 browser
  contracts in `tests/page/test_player.cjs` (tests are grouped by area in `tests/`, see `tests/README.md`). A rewrite keeps them green or replaces each one with an equivalent.

Run the offline checks from the repository root:

```
python -X utf8 -B -m unittest discover -s tests -t . -p "test_*.py"
node tests/page/test_player.cjs
```

---

## 0. Purpose and hard rules

The player plays music that helps the listener work and stay focused. Selection, interface and technology all
serve that goal (README "Принцип плеера"). The listener decides when the player is ready to share, based on how
well the music suits everyday work (README "Условия будущего выпуска").

These rules come from the owner and override convenience in any rewrite:

| # | Rule | Where |
|---|------|-------|
| H1 | **A track shown in the queue will play.** A skip, a like, a refresh or new scores never remove a shown track. Only the tail grows. Changing already-queued tracks is a far-future feature (#23). | README "Постоянная очередь"; `play_queue.py`; `test_play_queue.py::append_and_smaller_target_preserve_every_existing_entry`, `priority_changes_order_without_losing_occurrences` |
| H2 | **Only fully downloaded, verified local or RAM audio plays.** No live stream fallback, no other remix or version as a substitute. | README "Файлы и отсутствие сетевых обрывов"; `local_audio.py`; `test_local_audio.py::no_partial_download_in_play_queue`, `cloud_failure_is_unavailable_and_never_plays_local_substitute` |
| H3 | **Every automatic volume change is inaudible, and nothing is ever louder than the listener wants.** | `dev/volume-flow.md`; `volume/flow.py`; `tests/volume/` |
| H4 | **Listening data is exact.** Only audio that actually played counts. Seeks, buffering, pauses, mute and preview time are excluded. | README "Complete listening"; `player.html` `AudibleTime`; `test_intro.py`, `test_unheard.py` |
| H5 | **The Windows volume bar mirrors the real volume at once.** | the volume owner's state long poll (`GET /api/volume/state`), read by the exe's own strip (`VolumeStrip.cs`, #425) or, in a browser or an older exe, by the page; `/api/volume-wait` for an older page; `test_volume_routes.py`, `test_exe_volume_strip.py` |
| H6 | **No scrolling anywhere in the player window.** What does not fit is hidden. | No-scroll layout; `player.html` timeline/list layout; `test_player.cjs` "The timeline never overflows the plot" |
| H7 | **Personal accounts, listening history and media stay local.** Nothing personal goes to GitHub. | AGENTS.md; `data_scopes.py`; `dev/fork_check.py`; `test_fork_check.py`, `test_data_scopes.py` |
| H8 | **Keys never swallow input.** Global keys only listen, so they still type in other apps. | `desktop/windows/hotkeys/keys.py`; `test_keys.py` |
| H9 | **Updates never interrupt a track and never touch the listener's data folders.** | `updates.py`; `test_updates.py` |
| H10 | **Playback never breaks, whoever changes the code** (2026-12-31). The music starts at once, a skip sounds at once (within 0.5 s when the page holds the file, 2.5 s at most), a playing track never stalls and never goes silent; the recommendations are the next thing that must never break. | `tests/visual/playback/guard.mjs` (`playback.yml`); AGENTS.md section 7 |

---

## 1. Process architecture

| Part | What it is | Code |
|------|-----------|------|
| Worker | One long-running Python process (`music.py worker` / `ensure-worker`). Holds a single-instance lock (`cache/worker.lock`). Runs the HTTP server as a thread, the background source collection, downloads, the recommendation archive, Drive caching and the key listener. | `music.py`, `player.py`, `recommendation_archive.py`, `drive_audio.py` |
| HTTP server | `127.0.0.1:8791`, JSON API plus the page and `/api/audio` with byte Range. | `player.py` |
| Volume owner | One thread of the worker, started before the HTTP server: the only reader and writer of the Windows volume while the worker runs. It runs the volume rules and leads the active page's gain (section 9, ADR-0009). | `volume/owner.py`, `volume/flow.py` |
| Page | `player.html`, one self-contained file with no framework. It owns playback and the layout, plays the gain the volume owner gives, and reports every real event to the worker. | `player.html` |
| Keys | `desktop/windows/hotkeys/keys.py`, a separate `pythonw` process started and kept alive by the worker. It sends commands through `/api/cmd`: the worker hands the volume commands to the volume owner whenever it runs (it handles a hold of keys older than #443 itself and sends a tap to the page while it follows), and the rest to the page. A skip goes first to the exe's key window (`KeyCommands.cs`, `WM_COPYDATA`), which hands it to the page as a web message with no worker in between (#540), and so do the held skip key's `skimstart` and `skimstop` (#551); the page drops the worker's copy of the same press by its command and press time. | `keys.py`, `desktop/windows/__init__.py`, `KeyCommands.cs` |
| Window | Windows exe shell (C# WinForms + WebView2) with its own title bar and tray. Alternatives kept: Chrome `--app` PWA window and an Electron shell. | `desktop/windows/exe/*.cs`, `app/`, `desktop/main.js` |
| Desktop adapter | The only code that knows the OS. Everything else calls `desktop.*`. | `desktop/__init__.py`, `desktop/windows/`, `desktop/portable.py` |

Behaviour:

- The local API starts before the style model warms up. The source thread starts before the model too
  (`test_source_worker.py::canonical_worker_starts_source_thread_before_style_warmup`).
- The local API starts after the database preparation: schema upgrades, the source backfill of 7.4 and small
  clean-ups. The log line `worker: database prepared in N s before the server started` gives its length
  (#89; `test_source_worker.py::worker_start_logs_how_long_the_database_preparation_kept_the_server_waiting`).
- The worker hands the interpreter between its threads every 1 ms (`worker.SWITCH_INTERVAL_S`, Python's default is
  5 ms), so the HTTP thread, which waits for it after every system call, answers a key press or a page request
  quickly while a selection and the background jobs compute: with eight busy threads the median answer was about
  60 ms instead of about 300 ms on Linux (#429; `tests/desktop/test_answers_while_busy.py`, which CI also runs on
  Windows). On Windows the worker asks for a 1 ms timer (`desktop.fine_timer`), or every wait would end on the
  15.6 ms system tick. Moving that work into its own
  process is #370.
- A failing source step closes its connection and waits instead of spinning
  (`test_source_worker.py::source_failure_closes_connection_and_waits_instead_of_spinning`).
- **Page presence gate:** while a player page is open, bulk background work (metadata collection, sound
  indexing, taste embeddings, resource fetches) yields. Audio archiving keeps running
  (`test_preparation.py`, `test_source_worker.py::open_page_blocks_bulk_source_until_it_closes`,
  `test_recommendation_archive.py::open_player_keeps_audio_archiving_running_while_pausing_metadata`).
- Only one page receives commands. A newer page takes over and the older one pauses itself with
  "Playing in another window" (`player.html` `yieldToActivePage`; `test_recovery.py::page_commands_have_single_active_recipient`).
  When the active page closes (`/api/bye`), the most recently seen page still there (a poll within 40 s or one open
  now) receives the commands at once, so a key pressed right after the close reaches it; only the keys move, it is not
  told to play, and a page whose poll says its music sounds still takes them from it (#250;
  `test_recovery.py::closing_the_active_window_hands_the_keys_at_once_to_the_most_recently_seen_open_window`).
  When no page is left, or the active page stops polling for 40 s, the next page to poll receives the commands at
  once, before it plays a track (`page_bus.py`; `test_recovery.py::next_polling_page_gets_commands_when_active_page_is_gone`).
  A page whose long poll is still open counts as there, however long ago it began (Windows sleep moves the clock), and
  a page that takes the commands by polling tells the others to yield, then again when it starts a track. A page that
  holds them only by polling loses them to a page whose poll says its music sounds, so after sleep or a worker restart
  two windows never play at once and the pause key reaches what is heard (#521; in `test_recovery.py`:
  `keys_after_sleep_stay_with_the_page_whose_poll_is_open_and_a_takeover_yields_the_old_page`,
  `a_sounding_page_takes_the_keys_from_a_page_that_only_polled`,
  `a_page_that_polled_its_way_to_the_keys_yields_the_others_when_it_starts_a_track`).

### HTTP API (player.py)

| Endpoint | Purpose |
|----------|---------|
| `GET /` | the page (served uncached) |
| `GET /api/next` | committed queue plus reserve; `view=1` adds trust, `v` identifies the current track, `recent` the tracks the page played last (#392), `held` the spares it holds (#478) |
| `POST /api/event` | `{queue_id, videoId, kind: start/end/early/alt_x/unplayable:*/unheard/stalled, pos, dur, dwell, played, halfskip, manual_switch, …}` |
| `POST /api/rate` | `LIKE` / `DISLIKE` (with `dwell`/`pos`/`dur`); a missing or other rating is logged and changes nothing (`test_feedback.py::missing_or_unknown_rating_changes_nothing`); see 5.2 |
| `GET/POST /api/cmd` | the page long-polls for 25 s, with `playing=1` while its music sounds (see 13), and `skim=shown` or `skim=hidden` when it can skim (#544, #545); keys post `altx`, `altc`, `volup`, `pausetoggle`, `pause`, `resume`, `next`, `yield`, `reload`, and `skimstart`/`skimstop`, which reach only a page that said `skim=` (any other page gets `pausetoggle` for `skimstart` and nothing for `skimstop`; the answer says `to`, what went to the page, and `shown`, #545); `volup` goes to the volume owner whenever it runs, and its answer says `volume: "owner"` and what the tap did (`said`); so do `voldown` and `volcancel`, which only keys older than #443 send (with no Windows endpoint the owner answers a new hold of such keys without `volume: "owner"`, and they lower Windows themselves) |
| `GET /api/volume/state?token=` | the volume owner's state (section 9); an empty, stale or other-boot token answers at once, the current one waits up to 10 s for the next change; 404 when no owner runs |
| `POST /api/volume/page` | the page's report `{pid, gen, protocol, sounding, appliedGainDb, moment, store, leaving?}`; `{ok: true}` at once, 400 on bad types, 404 when no owner runs |
| `GET/POST /api/volume` | system volume `{volume 0–100, db}`, read on the owner thread; POST sets `db` or level only while the owner follows an older page, and sets nothing while it leads |
| `GET /api/volume-wait?db=` | held until the Windows volume differs from `db`: an older page's mirror (see 9) |
| `POST /api/volume-event` | an older page's raise with level, direction, second in track and queue occurrence; recorded while the owner follows, dropped while it leads (the flow records the likes itself) |
| `POST /api/startup` | time from page open to first sound, logged once per page |
| `POST /api/start-timing` | the page's record of the silence before a track start, or of a stall after it (a beacon); one worker log line each (2.1) |
| `GET /api/ui-version` | the page file's version, for live UI swap; from the first write of an update that needs a restart, the old worker answers `/`, `/ui/<name>.js`, `/app/*`, `/video`, this and `/api/ui-blocks` from the files as they were before it, so the page swaps only once the new worker serves the new ones (#455) |
| `GET/POST /api/update` | update state and `check` / `apply` (see 13) |
| `/api/alive`, `/api/bye`, `/api/ping` | page heartbeat, page closing, worker identity (root and pid) |
| `/api/stats`, `/api/resources`, `/api/downloads`, `/api/jev-usage` | diagnostics |
| `/api/guest`, `/api/guest-active` | guest catalogue and activation |
| `/api/accounts`, `/api/drive-login`, `/api/youtube-login`, `/api/sptoken` | sign-in state and flows |
| `/api/track` | details of one track |
| `/api/audio` | the audio bytes, with Range; one answer to a Range request carries at most 1 MiB (see 3.7) |

Only the player itself may call the API: its page (its own Origin on this server's port, `Sec-Fetch-Site: same-origin`)
and programs on this machine that send no Origin (the exe, the keys). A foreign or `null` Origin, a cross-site or
same-site `Sec-Fetch-Site` and a Host other than 127.0.0.1, localhost or [::1] get 403 before any route acts. Only
opening the page itself in a window may come from a link on another site (`test_foreign_pages.py`).

`/api/stats` answers at once with the last collected snapshot (`null` before the first one exists) and never makes
the request wait. A missing or expired snapshot (5 s) starts one collection on a background thread; its own reads
use a read-only connection without `music._lock` (`test_stats_refresh.py`). `?fresh=1` starts a collection even
while the snapshot is fresh; the algorithm panel sends it when its track changed. While the worker picks its first
track (no answer to `/api/next` yet, at most 90 s after it started) it starts no collection and answers what it has.
The panel reads from its first second, with or without a track, and counts its 15 s between reads from the end of the
previous one (`test_player.cjs`).

An answer slower than 1 s, or one that fails, leaves one line in `cache/worker.log` (#288): `server: slow GET
/api/ping 2370 ms`, or `server: failed GET /api/next 303 ms, OperationalError`. It names the method, the path without
its query string (`/app/*`, `/ui/*` for the page's files, `(no route)` for any other path), the time and counts: never
a track id, a title or the exception's message (the traceback stays in `cache/worker.err`). One line per method, path
and outcome (slow, or failed with that error) every 10 s at most; the next one ends with `(+N more)`. The page's long
polls (`GET /api/cmd`, `GET /api/volume/state`, and an older page's `GET /api/volume-wait`) and `GET /api/audio` write
none, so the time to the audio's headers is not in these lines (for a track start the `player: start` line below has it,
as `served=`). A slow or failed `/api/next` adds what it waited for: `view` (the quick answer from the committed
queue, when tried), `remembered` (a page's first ask answered from the options offered last, #396), `selection lock`, `music lock` (every wait for `music._lock`, also where `local_audio` or
`retention` takes it), `policy` (reading the queue policy; only a new database's first request writes its row, so only
that one can wait there for a busy database), `selection` (the rest of its time), the number of options it offered and
the Drive sign-in state. After a new database's first request the page's `/api/next` writes nothing, so another
connection's open write transaction does not make it wait (#86, `test_play_queue.py`). The clock starts when the
handler does, so time before that (the connection, the thread start) shows only on the client's side
(`test_slow_answers.py`, `test_next_timing_log.py`). The window's search panel (`#wlog`) shows the last 8 lines of
`worker.log`, so during a stall these lines fill it: each path the page polls can add one every 10 s.
`worker.log` moves to `worker.log.1` past 10 MB, one older file kept; a move Windows refuses is tried again
at the next line, and the panel reads on into `worker.log.1` just after a move (#252, `test_worklog.py`,
`test_stats_refresh.py`).

---

## 2. Playback page (player.html)

### 2.1 Start

- On open the page asks for the queue and plays the first prepared file at once. If the browser blocks
  autoplay, a **Включить музыку** button starts the same track by Enter or click, with no rating recorded
  (README "Сохранённое поведение", "Browser startup checks"; `test_player.cjs`; `dev/check_player_startup.py`).
- The exe's WebView2 profile and the Chrome `--app` profile allow autoplay
  (`test_app_window.py::player_opens_as_app_window_with_its_own_profile_and_sound_allowed`).
- The time to first sound is logged once per page, also when the page code is replaced in place (2.6, issue #101;
  `test_volume.py::first_sound_is_logged_once_per_page`, `test_player.cjs`). Its "worker up N s" counts from the
  worker's process start, the database preparation included
  (#89; `test_worker_start.py::worker_up_counts_from_the_process_start_not_from_the_server_start`).
- Every track start, not only the first, leaves one line in the worker log (`cache/worker.log`; for the exe
  `player\cache\worker.log`) that says how long the listener heard silence and where the time went (issue #287). The
  page keeps one record per silence: from leaving a track (or opening the page) to the next track's first sound, or to
  a pause, another window or closing the page, which end it first. After a skip the silence begins only when the
  skipped track stops sounding (issue #100): when the next track is there, that is the moment it sounds, and the
  record says `silence_ms=0`. A page replaced in place carries it on (2.6). The
  page sends it with `navigator.sendBeacon` to `POST /api/start-timing`, never through `api()` or the event chain, and
  the worker answers without the database or `music._lock`. The worker joins its own `/api/next` and `/api/audio`
  times that overlap the silence, by the clock the page and the worker share (`start_timing.py`;
  `test_start_timing.py`, `test_player.cjs`, `tests/visual` states `after-a-skip`, `skips-nothing-prepared`). Nothing
  is recorded for a guest or a preview. The tokens and their order are fixed, `-` is an empty value, and the line
  carries ids and numbers only, never a title or an artist:

  ```
  player: start silence_ms= cause= ended= named_ms= worker_ms= event_ms= next_ms= next_calls= pending= srv_next_ms=
    srv_next_calls= srv_next_open= load_ms= audio_ms= preloaded= ready= primed_ms= storage= seek= served= arrived_ms=
    tries= empty= failed= fail= skips= page_ms= late_ms= up_s= v=
  ```

  (written as one line). The log time is when the silence ended; it began `silence_ms` earlier. `named_ms`, `load_ms`
  and `arrived_ms` count from that beginning; the other `_ms` values are durations.
  - `cause`: what began it: `first` (the page opened), `end`, `early` (a skip), `alt_x` (right Ctrl), `unplayable`,
    `undo`, `resume` (Resume, also of a named track that had not sounded yet), `swap` (a page replaced in place while
    it waited), `retry`. `ended`: `playing` (the first sound), `paused`, `yielded` (another window), `closed`.
  - `event_ms` large: `/api/next` waited behind the page's event POSTs (#99), at most 1 s since #392.
  - `worker_ms`: how long the page waited for the worker to name a track, through "Нет готового трека" answers (`empty`)
    and their retries; `named_ms`: when the track that sounded was named. `next_ms`/`next_calls`: the page's own
    `/api/next` requests in that wait. `srv_next_ms`/`srv_next_calls`: the worker's own answers that overlapped the
    same wait, the longest part of one inside it and how many. `next_ms` about `srv_next_ms`, both large: the worker was slow (#82, #83, #85, #89).
    `next_ms` large with `srv_next_calls=0`: the request waited in the browser (#97, #103).
  - `pending=next` (or `event`): the silence ended with that request unanswered, its open time counted in `next_ms`
    and `worker_ms`. With `srv_next_open=1` the worker was still working on it; with `srv_next_calls=0` it never got
    there.
  - `load_ms`: when the named track's audio was loaded; `audio_ms`: from then to its first sound. `preloaded=true`:
    its element existed before the silence began, with `ready` its readyState then (4: enough to play; 0 while its
    whole file is still being fetched, 3.7) and `primed_ms` its age. `storage`: `local` or `google_drive`; `seek`: it starts part way in.
  - `served=<ram|disk|drive|local|missing>:<ms>`: how long the worker took to have the bytes of the track's first
    audio request in the silence ready (`+` when they were still not ready); `arrived_ms`: when that request reached
    the worker. `before`: no request in the silence, the element had its audio; `none`: none reached the worker.
    `audio_ms` large with `served=none`, or `arrived_ms` much larger than `load_ms`: the request waited in the
    browser (#98, #103).
  - `tries`: tracks named; `failed`/`fail`: unplayable ones and the last reason, a named track whose audio never
    started counted with `fail=stalled` (issue #98); `skips`: skips during the silence.
  - `page_ms`: the page's age; `late_ms`: the record reached the worker this long after the silence ended (requests
    queued in the browser); `up_s`: the worker's age, below `silence_ms`/1000 when it restarted during the silence
    (#108).
  - The starts that took a second or more: `grep -h 'player: start ' worker.log* | grep -E 'silence_ms=[0-9]{4,}'`,
    or in PowerShell `Select-String -Path player\cache\worker.log* -Pattern 'player: start silence_ms=\d{4,}'`.
- A track that had sounded and then stood still waiting for its audio for 200 ms or more leaves one more line, sent the
  same way with `kind: 'stall'` when it sounds again or is left (issue #371; `tests/desktop/test_start_timing.py`,
  `test_player.cjs` `testStallAfterStartIsRecorded`). A seek's wait is not a stall.

  ```
  player: stall stall_ms= ended= at_ms= after_ms= held= up_s= v=
  ```
- Every skip key command the page gets leaves a line, sent the same way with `kind: 'key'` (issue #445;
  `tests/desktop/test_start_timing.py` `KeyLine`, `test_player.cjs` `testSkipKeyJudgedByPressTimes`). `did`: `skip`,
  `restore`, `later` (kept while a skip still waits for its next track; once that track sounds the press skips it
  and leaves a second line, `skip`, with its own press time, so its `gap_ms` can be below 0; #479), or why it was
  ignored (`paused`; `empty`; `waiting` only from a page before #479, which dropped such a press);
  for the held key's `skimstart` and `skimstop` (#544): `skim`, `pause` (the window hidden or the music paused),
  `stop` (every `skimstop` but a twin), `twin`, `empty` (no track), or `skip` (a hold already over when its start
  came);
  `twin` (ignored: the other copy of this press had already come, #540; from the worker, its `to_worker_ms` is how
  long the worker kept it); `via`: `window` (the exe's key window, no worker) or `worker`; `press_ms`: from the press to the
  page, whichever way it came;
  `to_worker_ms`: from the press to the worker, `-` from an older keys.py; `to_page_ms`: from the worker to the page;
  `gap_ms`: from the press before. With keys.log (`tap skip`, and lines for presses that end without a tap) it shows
  where a press the listener says did nothing was lost.

  ```
  player: key cmd= did= via= press_ms= to_worker_ms= to_page_ms= gap_ms= up_s= v=
  ```

  `ended`: `playing` (it played on) or `left` (a skip, a pause, its end or a failure came first); `at_ms`: where in the
  track it stood; `after_ms`: how long after its first sound; `held`: whether its whole file was in the page's memory
  (#346). Nothing is recorded for a guest or a preview; after a swap from an older page the playing track's stalls
  are not recorded. The stalls: `grep -h 'player: stall ' worker.log*`.
- Each video of the track card (the music video, the live performance; #266) leaves a line, sent the same way with
  `kind: 'video'`, when it is first shown in place of its still or when its frame goes before that (issue #497;
  `tests/desktop/test_start_timing.py` `VideoLine`, `tests/visual` states "each video tells the worker how long it took
  to be shown" and "a video the track left before it was shown says so"). `ended`: `shown`, `left` (the track, the
  screen or a new version of the block went first), `failed` (YouTube cannot play it here) or `poor` (found too poor
  for a screen while this frame lived); `frame`: 1 for the screen's first frame, more for one made again after its
  screen lost its place; `at_s`: where in the song this screen was built; `made_ms`: from then to the frame;
  `ready_ms`, `playing_ms`: from the frame to YouTube's player ready and the video playing; `end_ms`: from the frame to
  its end (shown, or gone); `lines`: its stream's quality then (a video is shown only once it is sharp enough for its
  screen, #408). The times include a hidden window or a paused song, when the video waits. A page that is replaced or
  closed leaves no line for its videos not shown yet. The late videos: `grep -h 'player: video ' worker.log*`.

  ```
  player: video screen= ended= frame= at_s= made_ms= ready_ms= playing_ms= end_ms= lines= up_s= v=
  ```
- Every change of track leaves a line of how the listener's own window drew it (issue #569; `test_start_timing.py`
  `FramesLine`, `test_player.cjs` `testChangeOfTrackSendsItsFrames`): `cause` (`skip`, `end`, `first`, `restore` for
  a skip taken back, `other`); over the 2 s after the new track came on show (`span_ms`, shorter when the next change
  came first), `frames` drawn and the `late` ones (over 25 ms after the one before), the `worst_ms` gap, `first_ms` to
  the first frame after the change and `press_ms` from the skip key's press to it, the main thread's time in Long
  Animation Frames (frames over 50 ms, `busy_ms`) with its `script_ms` (scripts of 5 ms or more) and `layout_ms`
  (rendering: rAF callbacks, style, layout and paint) and the longest script (`top`); each of those frames of 50 ms
  or more (`long`, up to four, `<ms after the change>+<ms>r<rendering ms>s<scripts>b<blocking ms>`) and the frames
  (`f`) and pictures (`i`) put into the page or loaded outside it (`loads`, up to eight, `<kind><ms after the
  change>`, then `+<ms>` until its load ended when that came inside the 2 s; #587, `none` when there were none); the window's `size` in CSS
  pixels, its pixel density `dpr` (x100) and whether it was `shown`. Only a change of the track on show counts: a page
  swapped in place, or an undo of a skip that never reached the screen, sends none. These are main-thread frames:
  animations the compositor runs alone (the page flip, the queue's slide) can drop frames they do not see. The CI
  checks measure the test browser; these lines are the owner's window: `grep -h 'player: frames ' worker.log*`.

  ```
  player: frames cause= span_ms= frames= late= worst_ms= first_ms= press_ms= busy_ms= script_ms= layout_ms= top= long= loads= size= dpr= shown= up_s= v=
  ```
- When nothing is ready: "Нет готового трека" / "готовлю полностью загруженные треки". When only the library is
  available: "Играет из твоей библиотеки · Новые треки скачиваются". The page never switches to an
  unloaded stream (`test_player.cjs`).
- While nothing is prepared and the worker has not named a track, the window says that it waits: after 1.5 s the
  title is "Выбираю первый трек…" or "Выбираю следующий трек…" and the track that was left is no longer shown
  as the current one; the status line says "Жду трек…" and, from ten seconds on, for how long. A worker
  that answers sooner shows none of this (`test_player.cjs`; `tests/visual`, states `first-track-waiting`,
  `first-track-waiting-minutes`, `track-ends-nothing-prepared`).
- A skip (the skip key, right Ctrl, the `next` command, the media Next button) keeps the skipped track playing until
  the next track sounds, and pauses it in that same moment, so a skip never ends in silence (issue #100). The skip is
  reported at once as before, and the skipped track's listening clock stops there: what it plays after the skip is
  not listening time. While it plays on, it winds forward like a tape (the owner's wish, 2027-01-01, #503), so the
  wait lets the listener hear what the skip leaves behind: at once a wind of 0.5 s (its speed rises and falls back,
  its pitch with it, at half the gain, since a raised pitch sounds louder); a held track then jumps ahead to the
  next of its signature moments at least 1 s ahead (the `moments` of the option it came as: where the passages that
  tell which track it is begin, read from the snippet store, #543/#556; a track that only came in a queue view or as
  a planned track has them only from an earlier option answer), or, with none left ahead, a quarter of what is left
  or 8 s, whichever is more, and plays 1.5 s at its own speed; then the next wind, until the next track sounds. A
  wind peaks at 1.6x while nothing of the next track has come and at 3.5x once it is held or ready,
  so the winds tell how it is coming. A streamed track left only winds (a seek would ask the network the next track
  needs), none winds or jumps within 3 s of its end, the wind only lowers the track left, a new gain keeps it lower,
  and the track left is back at its own speed, pitch and gain when it stops or an undo brings it back. A held next
  track still takes 0.3-0.5 s to sound in the window (#452), so an ordinary skip is heard as one short wind; an end
  started early (#452) does not wind (`player.html` `windUp`, `test_player.cjs` `testTracksPlayFromMemory` (13)).
  While it plays on, the window keeps showing it and its position; when the next track is not there at once, the
  status line says "Следующий трек ещё не готов" (with nothing prepared at once, with a named track whose audio has
  not started after 1.5 s), and the page asks the worker, again every second while its answer brings no track. A
  further press of the skip key is kept until the next track sounds, whether it is named yet or not, and then skips
  it: a track named for the skip, which the window shows as the next one, is never left unheard (H1), and no press is
  lost (#479; it used to be dropped, and the listener had to press again). A quick second tap takes the kept press
  back, a pause or another window drops it, and a press kept for over 30 s is dropped (`LATER_SKIP_MS`); its worker
  log line says `later`, and the skip it makes says `skip` (`test_player.cjs`
  `testSkipKeepsTheTrackUntilTheNextSounds`, the playback guard's "never skipped" claim). A track whose audio never
  starts is given up as below (issue #98). The Like key rates nothing meanwhile. When the skipped track runs out, its
  file fails or something outside the player pauses it first, the silence begins there and the window shows the wait
  above, its clock counting from then, or the named track with "Жду звук…". The skipped track is not
  reported again then: not as `end` when it runs out, nor as `start` when something outside the player plays it
  again. A track that ended by itself, a failed file and a track that was never heard have nothing to keep playing:
  the page moves on as before (`test_player.cjs`; `tests/visual`, states `skips-nothing-prepared`,
  `like-while-waiting`; `swap.spec.mjs`, "after a skip").
- When nothing is prepared and a queue request is already on its way (the page asks every 3 s), the next track comes
  from that answer: the page asks again only if that answer brought no track or failed. So a quick skip after 3 s of
  listening starts on the first answer, not on a second `/api/next` behind it (issue #289; `test_player.cjs`).
- A pause or another window that takes over such a wait keeps the track that was left out of the window and out of
  the speakers: the title stays "Выбираю следующий трек…", and **Продолжить музыку**, **Включить музыку** or the media Play
  button ask the worker for the next track instead of playing the left one again, and the Like key does not start it
  either. A page replaced in place keeps this (issue #143; `test_player.cjs`; `tests/visual`, state `paused-while-waiting`).
  A skipped track that still plays on stops with the pause too; when the next track was already named, the window
  shows that one, and Resume plays it (issue #100).
- A failed first queue request retries the already filled FIFO (`test_player.cjs`).
- A named track whose audio has not started 8 s after the page loaded it, with no error (an audio request that hangs
  in the browser raises none), is given up when another prepared track is buffered (held whole in memory, 3.7): the page
  plays the first such track in the order it would play them (the queue, then the options), reports the stuck one
  once as `stalled` (2.2), says so in the notice line, and puts it back right after the track that plays, once per
  page, so it stays shown and plays next; after a skip the skipped track plays on meanwhile (issue #100). A second
  give-up on the same track reports it again and skips it. With
  nothing buffered the page keeps waiting on the track, with "Жду звук…", and looks again every 2 s. A
  pause stops the count and Resume starts it again; a start the browser refused waits for **Включить музыку** instead; a
  page replaced in place, and a skip taken back (2.3), watch the track again (issue #98; `test_player.cjs`,
  `test_unheard.py`). Among options
  with equal scores the page prefers one whose audio is held; which options are offered stays the worker's choice.

### 2.2 Events the page reports

- `start` when audio really begins (`begun()`), once per occurrence. Selecting a prepared file is not
  evidence of playback.
- `end` on a natural end, `early` / `alt_x` on a manual skip, `unplayable:<code>` on a real failure, which
  shows «Не удалось сыграть …» and moves on.
- `stalled` when the page gave up waiting for a track's audio (2.1). It is neither a skip nor a failure: the worker
  only logs it, the track stays in the queue and eligible (H1), and nothing is learnt from it
  (`test_unheard.py::a_stalled_start_is_neither_a_skip_nor_a_failure`).
- Each event carries `dwell` (seconds really listened), `played` (the actual heard ranges), `halfskip`,
  `queue_id`, `queue_size` and `manual_switch`.
- **Dwell** grows only while the position advances by less than 2.5 s per 1 s tick, so a seek is never
  listening time (`player.html` `startClocks`; `test_recovery.py::dwell_reward_ignores_seek_position`).
- **Heard ranges** (`AudibleTime`) count only while playback and the monotonic clock both advance, excluding
  pause, mute, buffering and seeking. A reused audio element does not inherit its earlier `played` history.
  Clock fragmentation does not shrink a long listen, and gaps are not padded (README "Complete listening";
  `test_intro.py::clock_fragmentation_*`, `observed_native_clock_split_*`, `overlapping_or_invalid_later_ranges_*`;
  `dev/check_played_ranges.py`).
- **Up to the key press** (the owner, 2027-01-01: every millisecond matters, #506). A skip from the keys carries the
  moment the key went down (`at`, ms since the epoch, #445). The listening between that moment and the page acting on
  the command (seen from about 50 ms to 3 s when the worker was slow) is not the listener's: what sounded in it
  (`AudibleTime.heardSince`, on the audio's own clock, so a stall, pause or mute after the press cuts nothing) leaves
  `dwell`, the end of `played`, `reaction_ms` and `pos`, and the event says how late the command came in
  `press_late_ms`. A press before any sound leaves no range and gives no reaction sample, so the event is `unheard`
  (3.6); so is a press kept during a hand-off (#479) and taken once its track sounds, if it waited at most 10 s
  (one kept longer is measured as it comes). keys.py stamps with Python's wall clock, which
  on Windows ticks about every 16 ms, so the cut is that precise. A stamp more than 10 s
  old or ahead of the clock is a clock that moved, and the skip is measured as it comes (`test_player.cjs`
  `testSkipIsMeasuredUpToTheKeyPress`).
- On `pagehide` the page sends a pending skip by beacon only if something was actually heard, then `/api/bye`.
  Closing a paused or blocked page is not a skip, and a skip whose track still plays on (2.1) is not reported a
  second time (`test_player.cjs`).

### 2.3 Skip gesture (Alt+X rule, now the skip key)

- First press: the next ready file plays at once. With none ready the track plays on until the next one sounds
  (2.1, issue #100). The old event is held for 200 ms.
- "Within 200 ms" is measured between the key presses, never between the commands' arrival (issue #445): keys.py
  sends the press time with `altx` (`at`, ms since the epoch), the worker adds its own receipt time (`got`), and a
  busy worker that hands two presses 0.8 s apart to the page back to back, in either order, never undoes the skip.
  A command the worker stamped without `at` (an older keys.py) never restores; a later press commits the gesture and
  is a skip of its own, ignored while a skip still waits for its next track to sound
  (`test_player.cjs` `testSkipKeyJudgedByPressTimes`).
- The press comes as the key goes down (#575), so a press that becomes a hold or part of a shortcut has already
  skipped: a hold skims on from that skip (or, with the window hidden, takes it back and pauses), and `altxundo` takes
  it back, the track going on exactly where it was (section 10, `test_player.cjs` `testSkipOnKeyDown`).
- Inside the exe a press also comes straight from the keys as a web message (#540, `KeyCommands.cs`), taken while the
  page's music sounds, hands over or a skip gesture is open; a press within 200 ms of one the window left to the worker
  goes to the worker too, so both taps of a gesture come the same way. The copy of a press that comes second, by its
  `cmd` and `at`, is dropped (`test_player.cjs` `testSkipThroughTheExeWindow`).
- Second press within 200 ms: the previous track comes back, the same audio element, and jumps to
  `p + 0.3·(duration − p)`, where p is the position at the first press. The cancelled transition records
  no skip, sends no preview start to platforms and adds nothing to the queue. The restored track is marked
  `halfskip`, and the jump does not count as listening (README "Alt+X, источники"; `player.html` `altx`,
  `restoreAltx`; `test_player.cjs` "Target uses first-press position…", "Canceled preview creates no learning
  or platform event", "Double restores old audio even while queue is empty").
- The restored track is the current one again, also when nothing was prepared and the page had begun to wait for
  the next track: that wait ends, and a pause right after it resumes the restored track (2.1, issue #143;
  `test_player.cjs`). A track that played on because the next one had not sounded yet (2.1) never stopped: it goes
  on where it is, with no jump, its listening clock runs again, and it keeps the `halfskip` mark it had (issue #100).
- After 200 ms the skip commits: the old event is sent once and the preview start once.
- Visual: the plot dims while the gesture is pending, then the next track slides in from the left (timeline)
  or from below (list) when it comes on show. After a skip whose next track has not sounded yet (2.1), the dim ends
  when the skip commits and the slide waits for that track to sound (issue #100). Reduced motion turns this off.
  Audio never waits for animation (`test_player.cjs`).

#### Skim: the skip key held (#544)

- The owner, 2027-01-01: holding the skip key with the window open skims, as fast as possible yet slowly enough that
  each track can be recognised in a glance; letting go stays on the track that sounds. The keys send `skimstart`
  (`at`: the key-down) once the key is held 600 ms, and `skimstop` (`at`: the key-up) as the press ends (section 10,
  #545). Every poll says `skim=shown` or `skim=hidden` (`document.visibilityState`).
- `skimstart` with the window shown skips at once, as a tap would (the press's own skip; while a skip still waits
  for its track to sound, the track left playing on, that skip is the press's own), then steps on each time the track
  on show has started and sounded 1.5 s (`SKIM_DWELL_MS`, counted from the moment it last began to sound, a resume
  included, so a later step never passes a track slow to sound unheard). Each step is an ordinary skip
  (2.3): it keeps the hand-off (2.1) and the wind (#505), commits its `early` event with the heard time, and leaves no
  key line of its own.
- `skimstop` ends the skim. Each later step stays open until its track sounds, at least 1 s (`SKIM_UNDO_MS`) and at
  most 5 s: a `skimstop` whose `at` is before that step, or that comes while the listener still hears the track
  left, takes the step back, to where the track was, so a release that reached the page late still stays on the track
  the listener let go on. The first step is the press's own skip and stays. A tap, or a new hold, pressed after the
  hold began ends the skim the same way first. A skim with no `skimstop` ends by itself after 30 s (`SKIM_MAX_MS`),
  short because each step teaches the picks a skip; a pause or a window that gives way to another ends it too.
- With the window hidden or the music paused, `skimstart` toggles the emergency pause (2.5) and `skimstop` changes
  nothing (its key line says `stop`). A `skimstop` that came before its `skimstart` makes that start one skip and no skim.
- The exe's key window may hand both to the page first (#541); the worker's copy is a twin, dropped by `cmd` and `at`
  like a press (`keyCommandTwin`). A page swap waits for a skim to end (`LIVE.handover`).
- `player.html` `skimStart`, `skimTick`, `skimStop`, `skimEnd`; `test_player.cjs` `testSkimWhileTheSkipKeyIsHeld`;
  the playback guard holds the key 7 s once a run (`tests/visual/playback/guard.mjs`).

### 2.4 Like

- `altc` / `like()`: if the track has not started or is paused, it resumes instead of liking. Otherwise it
  records `like`, posts `/api/rate LIKE`, refills and shows "👍 title" (`player.html` `like`).
- A volume raise also counts as a like (see 9).

### 2.5 Emergency pause

- `pause` stops at once on key-down, and stays paused across repeats, pending starts and queue replies.
  `pausetoggle` (holding the skip key for 600 ms with the window hidden, or on a page that cannot skim, #545) toggles it. **Продолжить музыку** or the media Play button
  continues the same track and position; a pause that came while the page waited for the next track resumes that
  wait instead (2.1). It records no start, no like and no volume change
  (README; `player.html` `emergencyPause`, `resumePlayback`; `test_player.cjs` "Pause does not create listening
  feedback", "Resuming an existing occurrence is not another start or a like", "An outstanding queue request
  cannot start audio after Emergency Pause").

### 2.6 Live UI swap (M58)

- When `player.html` changes on disk, the open page loads the new code in place without a reload and without
  stopping the sound. The old generation hands over its full state (`LIVE.handover`: queue, current track,
  audio elements, dwell, heard ranges, gesture state, the volume owner's state, its token and the gain, plus the
  older volume fields an older page reads). The old generation tells the volume owner that it leaves, and the new one
  reports under a new generation of the same page at once, at the end of its code, with the handed track's sounding,
  so the owner goes on leading with the gain it plays. The owner keeps leading between the two, up to 1 s, with no
  change of its own, then follows and adopts the new generation in one step, keeping its own levels
  (dev/volume-flow.md "A swap in place"). A pending skip gesture blocks the handover until it finishes, and so does a
  skipped track that still plays on (2.1): the code is replaced once the next track sounds or the skipped one has
  stopped (`player.html` end; `test_live_ui.py`; `test_player.cjs` `testVolumeLeavingOnHandover`,
  `testV2HandoverServesAnOlderPage`; `tests/visual/swap.spec.mjs`). Meanwhile the host fetches and parses the page
  again every second, for as long as that track plays, which can be minutes when the worker is slow.
- A page from before #285 hands over its own gain and level; the new code merges them into the store before its first
  report (`testV2AdoptsV1Handover`). A page from before the volume flow hands over no gain, so the new code keeps 0 dB.

### 2.7 Preview and dev modes

- `?preview` lays out without playing or taking commands. `?guest` is guest mode (14.3). `?dev` shows the
  diagnostics panels: selection lab, resources, Codex/Jev usage, Drive tracks, recent events.

---

## 3. Queue (play_queue.py, player.py `/api/next`)

### 3.1 Commitment

- The shown queue is the SQLite table `play_queue`. Every entry has a permanent `queue_id`.
- **Only an actual start, an explicit playback failure, or a confirmed unheard skip consumes an entry**, and
  only that exact occurrence. A repeated acknowledgement consumes nothing
  (`play_queue.consume`; `test_play_queue.py::only_actual_start_or_explicit_failure_consumes_matching_occurrence`,
  `duplicate_start_acknowledgement_does_not_report_premature_listening`; `test_unheard.py::concurrent_deliveries_*`).
- Refresh, like, skip and new scores never remove entries (`append_and_smaller_target_preserve_every_existing_entry`,
  `audio_metadata_refresh_preserves_persistent_fifo`).
- The queue survives restarts (`fifo_survives_connection_restart`). The server queue has no client-side cap.
- A late queue reply is compared with the current and already played tracks. Duplicates and skipped IDs are not
  re-queued during fast switches (README).
- The track is marked served before a refill can re-queue it (`start_marks_track_served_before_refill_can_requeue_it`).
- The page sends the last 30 tracks it played with `/api/next` (`recent=`, the current one left out), and the
  worker neither offers nor admits them, even before their starts are recorded. The page waits at most 1 s for its
  event chain before it asks: on a busy worker each event took 7-13 s, the page asked only after all of them, and
  after a few quick skips every option it held had already played (#392; `test_events_without_selection_lock.py`,
  `test_bad_requests.py`, `test_player.cjs` `testNextCarriesWhatPlayed`).
- While the listener skims (two tracks started within 20 s) or the last answer is nearly used up (fewer than three
  queued tracks and options left), it also sends the spares it holds beyond the options on show (`held=`, at most
  16), and the worker leaves them out too, without counting them as plays. Not on every ask: each different list
  reshuffles the worker's pool, and the options would change all through a track that is simply being listened to. Each answer then brings tracks the page does not have: a skim through the
  options while a slow answer was on its way had played what that answer then offered, and the next skip waited about
  6 s for the worker (#478; `test_events_without_selection_lock.py`, `test_bad_requests.py`, `test_player.cjs`
  `testNextNamesTheSparesHeld`, the playback guard's seed 11).
- Only measured tracks are offered (#567, the owner, 2027-01-01): an exploration answer's options, kept tracks
  included, leave out every track whose whole-track sound (`audio_features` CLAP vector) the picks do not know yet, so
  the sound-based picks (#507, #528, #570) work on every option. Nothing is deleted: a track is offered once the
  backfill has measured it. While fewer measured new options are playable than one answer's reserve and its
  `SPARE_OPTIONS`, every track is offered as before, and a broken sound record changes nothing (`_measured_only`,
  `MEASURED_ONLY`; `test_measured_only.py`). Only new options count: the backfill measures played tracks first, and
  measured kept tracks alone would leave an answer of replays. The Drive asks stay as they were (measured recordings
  first, `_sound_first`). While the rule applies, the backfill's "last options first" list holds measured tracks
  only, so it measures in its base order. Right after a worker start the vectors are still
  being read into memory, so the first answers may offer every track. Known songs count as measured tracks like any
  other; they still go after the others (#447).
- Far sound is left out (#616, the owner, 2027-01-02): new options that sound as far from the listener's record as
  the farthest half of the measured archive (`retention.taste_raw` below `retention.taste_cut`, `TASTE_FAR_SHARE`)
  are not offered; on the live archive a first play of the farther half was kept 26% of the time against 41% (since
  2026-12-20, 17% against 21%). The cut is measured on 4000 archive vectors outside the worker's lock, again every
  `TASTE_CUT_S` (10 minutes) or when the archive in memory grows, and not before 5000 archive vectors besides the
  record's own are in memory. Nothing is deleted and kept tracks stay. While fewer near options are playable than one answer's
  reserve and its `SPARE_OPTIONS`, every option stays, and a broken record changes nothing (`_near_only`,
  `NEAR_ONLY`; `test_near_only.py`).
- Tracks the listener kept come back (#490, 2027-01-01). A track heard through is otherwise never offered again
  (`_blocked`), yet a repeat of a kept track was kept 66% of the time against 44% for a first play. So a third of an
  exploration answer's options, rounded up (`FAVOURITE_SHARE`: 2 of the usual 4), are tracks the listener held through
  or liked with a mean reward of at least `FAVOURITE_MEAN` over their plays, with audio ready, not disliked or
  unplayable, not started in the last 3 days and not just left unheard, least recently played first; they take turns
  with the new options, fill what new options leave (a sung one, #447, takes no kept slot; the untried-source slot of
  M69 stays), carry `favourite` and start their `why_pick` with «заходил раньше». The spares
  (#441) keep the same share (#553: 3 of 8), new tracks first, kept tracks fill only the spare places no new track
  is left for, and songs come last: spares drawn from all scores were mostly replays, and in a skim replays were
  kept no more often than new tracks. They go through the same playable
  walk (while Drive is the only store, only cached ones), so H1 holds. While Drive is the only store, each answer
  asks Drive first for the two least recently played kept tracks not cached yet that a download can fetch
  (`FAVOURITE_PREFETCH`; registered, within a RAM buffer, not barred after a failure, so one that never downloads
  does not hold the place), then for at most `COLD_PREFETCH` (6) other cold recordings of the walk. The prefetch
  queue holds 8 and drops the rest; before #518 the walk's hundred cold recordings came first, and only 16 of 411
  kept tracks were in the disk cache. Being first, kept tracks take the first place that frees up in each answer
  (`test_kept_tracks_return.py`; `test_next_availability.py`). Known vocals do not change which kept tracks are
  fetched. The `COLD_PREFETCH` places go by the session's sound (#528), chosen from the whole archive, not only from
  what the walk names: among the walkable uncached recordings with a measured sound (at most `SOUND_ARCHIVE_POOL`,
  5000, a sample that changes with the current track; not the session's own plays, the current track or a kept track
  asked already), those whose pull is above `SOUND_ASK_MIN` and that pass the title rules and can be fetched (the
  first `SOUND_ASK_LOOK`, 24, checked like the kept asks) come first, most alike first, leaving `SOUND_USUAL_ASKS` (2) places to the walk's usual asks (the first two cold ones of each chunk)
  of unknown or neutral sound, so Drive keeps bringing new sounds; the usual asks that sound like what was left quickly
  go last. Each play weighs by its reward taken from the session's recency-weighted mean while that mean is below 0,
  so while every play is a skip the one held longer still pulls and equal skips move nothing, while kept tracks keep
  their full pull, and a lone skip fetches what sounds least like it (`retention.sound_pull`). The vectors of the whole measured archive are read into memory by a background thread
  (`retention.sound_archive`: keyed chunks of 500 on its own read-only connection, again every 6 hours as the
  backfill adds, while `sound_known` brings the walk's new ids sooner; half precision, about 1.3 KB a track in memory); without a session, a measured sound or a readable record the
  asks are the walk's, as before (`test_sound_selection.py`).
- The listener's whole record steers too (#570, `retention.taste`): a candidate scores by how much closer its 5
  nearest kept tracks sound than its 5 nearest skipped ones (the latest 1000 of each, by their latest verdict; a track
  whose volume the listener raised counts as kept, never as skipped; a track is never compared with itself; both sides
  cut to the same size, newest kept), taken from the median of the candidates' own scores, over `TASTE_SCALE` and
  clipped to -1..1, once 20 measured kept and 20 skipped tracks exist. The equal sides and the median keep a measured
  track from being favoured or held back just for being measured. It adds `TASTE_WEIGHT` (0.25) times that to
  the source score, shows as `bet_components.taste` and `bet_contributions.taste`, and says «похоже на то, что ты
  дослушивал» or «…пропускал» in `why_pick`; the Drive asks add it to the session's pull in the same proportion, so a
  skim that keeps nothing still fetches what the listener kept before. While skimming, the session is nearly all
  skips and taught the picks only what to avoid; on the live plays since the skim began (Dec 31 19:00 UTC, 246 first
  plays) the top quarter by this score was kept 19% of the time and the bottom one 5% (`test_taste.py`).
- An exploration answer also carries `spare`: up to eight next best options after its own (`SPARE_OPTIONS`), none of
  them offered already. The page keeps them, with the options of earlier answers that never played, and takes one
  only once every option of the last answer has played, so a burst of quick skips never waits 8-25 s for a busy
  worker while the track left plays on (#441). While the answer has options left, the page chooses among them as
  before, and the options and their order are the same as without spares (`test_next_availability.py`,
  `test_player.cjs` `testSkipBurstTakesASpare`, the playback guard's burst of four presses). A first ask answered from
  `cache/last-options.json` carries the spares kept with it, checked as its options are (#578): a window opened twice in
  a row had used up the options left, and its first skip waited 24 s for a selection. When fewer than 4 playable tracks
  are left of it, tracks the listener kept fill it up to 6 (`player._kept_fill`, #580), read without the worker's lock
  and checked the same way; the real selection runs on the page's next ask. The owner's rule (2026-12-31): a skip may wait for the connection, and
  for nothing else. The spares are there so that a listener who skips past every option of the last answer waits for
  the download of the next track on show, not for the worker's choice; only when the kept spares run out too does a
  skip wait for the worker. Spares are a pool, not a promise: only the track on show as next is sure to play (H1).
- A page's first ask (no current track) is answered from the options the worker offered last, kept in
  `cache/last-options.json` beside the database, without what was served or played since (`_blocked`), what started
  meanwhile and what has no audio any more; its spares pass the same checks, and when no option is left one spare
  becomes the track to start with. Nothing of a skip burst carries over (no start part way in, the usual
  reserve), options get fresh ids, and a named track whose queue entry is gone becomes an option. What the listener
  rejected since (Alt+X) or what cannot play is left out as the committed view leaves it out. In single-track mode
  nothing is committed, so the quick view had nothing to serve, and the first track after the player opened waited
  13-99 s for a full selection. It reads only the rows of the tracks it offers: on a busy worker
  every row fetched waits for the interpreter, and reading every Drive recording took 11 s (#428,
  `test_keyed_reads.py`). With nothing left, or no file, the selection runs
  as before; the page's next ask runs a fresh one (#396; `test_first_ask_remembered.py`).
- A busy selector serves existing commitments without writing (`busy_selector_serves_existing_playable_commitments_without_writes`,
  `startup_uses_committed_audio_while_a_writer_is_active`).

### 3.2 Admission after each transition

| Transition | Added to the tail | Net length change |
|-----------|------------------:|------------------:|
| Manual skip | 2 | +1 |
| First natural end in a row | 0 | −1 |
| Second and later natural ends in a row | 1 | 0 |

A manual skip resets the streak. A cancelled double skip, a like or closing the page adds nothing. Receipts are
stored, so a repeated delivery does not add twice. There is no upper cap and no shrink timer. An empty new
database starts with two tracks (README "Постоянная очередь"; `play_queue.note_transition`;
`test_play_queue.py::exact_manual_auto_auto_auto_manual_auto_admission_sequence`,
`each_manual_switch_admits_two_after_consuming_one_without_cap`, `concurrent_refills_append_once_and_return_same_fifo`).

### 3.3 Order: stakes

- Waiting entries are ordered by their stake (bet), alternating high and low ends (`alternating_stakes`,
  `next_low` flips on each start). Equal or unknown stakes keep their admission order
  (`equal_and_unknown_stakes_keep_their_queue_order`, `one_slot_refills_alternate_extremes_of_ready_tracks`,
  `stake_sequence_persists_across_starts_and_connections`).
- Stakes are repriced after new plays or ratings. Repricing changes only metadata, never membership or the file
  (`reprice`; `priority_changes_order_without_losing_occurrences`; `raw_stakes_are_stable_without_random_resampling`).
- **Bounded wait (M33):** an entry passed over by 6 starts goes next, whatever its stake. Its displayed stake is
  unchanged (`MAX_PASSED`; `test_queue_fairness.py`).
- **SoundCloud spacing:** at most one SoundCloud track after every 3 primary tracks
  (`PRIMARY_TRACKS_BETWEEN_SOUNDCLOUD`; `soundcloud_supplements_three_primary_tracks_at_a_time`).
- **Gap (H1):** because waiting entries are re-sorted by stake after repricing, the *order* of already shown tracks
  can change, though none is dropped. The owner's rule says only the tail grows. See 17.

### 3.4 Trust ("Знакомство и доверие")

- Trust grows with the listened share, the error of past stakes and the size of the catalogue, weighted towards
  recent plays (`trust_profile`; `trust_scales_with_listening_and_ready_audio`,
  `trust_uses_catalog_listened_fraction_and_forecast_accuracy`).
- Trust ≤ 50: the page shows one planned next track. The next track is chosen from the ready reserve by being
  most different from the current one, with the stake weighed in (#593, 2027-01-01: `CHOICE_BET_WEIGHT`, a bet 0.1
  higher balances a distance 0.2 larger, so across the live spread of bets the stake usually decides; an option
  without a bet counts as the others' mean, and a song (`vocal_last`) as the lowest of them). With the queue
  visible outside a skip burst the choice stays by mood alone. Before, the stake was
  ignored, and since few tracks were kept trust stayed low, so the probing happened among weak options as often as
  strong ones while the top half by bet was kept two to three times as often. No head is committed
  (`exploration_offers_ready_files_without_committing_a_head`; `test_player.cjs` "Among close bets the immediate
  choice maximizes difference", "A much stronger option wins over a far weak one", "Low contact has prepared
  options and no committed head").
- Trust > 50: commitments as in 3.1 and retention scoring (`trust_offers_one_pinned_head_and_keeps_previous_commitments`).
- Acquaintance gives unexplored styles a chance (`acquaintance_gives_unexplored_styles_a_chance`).
- Exploration scores across the whole library instead of looping the newest playlist, and deduplicates the real
  source under a generic pool source (`exploration_scores_across_library_instead_of_looping_newest_playlist`,
  `exploration_deduplicates_real_source_under_generic_pool_source`).

### 3.5 Pace: cadence, rapid skipping, bursts

- **Cadence** = weighted mean dwell of the last 8 moves in 30 min. Candidate depth is 400 if cadence ≥ 30 s,
  240 if > 8 s, otherwise 80. Exploration is 0.1, 0.5 or 1.0 on the same thresholds (`play_queue.read_policy`;
  `dwell_not_seek_cursor_sets_cadence`, `fast_changes_grow_buffer_and_long_hold_deepens_selection`).
- **Rapid mode:** after 3 confirmed manual skips of ≤ 8 s within 45 s, the next tracks may start at a detected
  strong moment (or a third of the track). A hold of 30 s or 45 s passing ends it
  (`three_fast_manual_skips_allow_detected_start_until_long_hold`, `cancelled_or_duplicate_gestures_do_not_trigger_rapid_mode`).
- **Burst:** 3 or more skips with ≤ 2 s dwell within 12 s widen the ready reserve from 4 to 8 (12 at 5 skips) and
  vary the ready files without consuming commitments (`burst_expands_only_after_repeated_quick_skips_and_releases_on_hold`,
  `burst_view_varies_ready_files_without_consuming_commitments`).
- Manual skips increase background work (Jev batch 40 → 72, catalogue samples 6 → 14, text embeddings 32 → 96) and
  this ages out (`manual_skips_increase_background_work_and_age_out`; README "Джеф").

### 3.6 Unheard skips

- A deliberate skip with explicitly empty measured coverage is `unheard`: no reward, no forecast correction, no
  trust evidence, no platform listen. It still counts toward rapid-skip effort, consumes that occurrence once,
  and defers the track for 30 minutes without a durable dislike. Any positive coverage counts as listening, even
  if it rounds to 0 s (README; `test_unheard.py`).

### 3.7 Ready reserve and preparation

- The page prepares the current file, the next track on show, the next five and the options, and holds each one whole
  in memory: it fetches them one at a time, in that order, with a request without Range, and plays each from a `blob:`
  URL (#346). The current track and the next on show do not wait behind a later track's fetch: that one stops and is
  fetched again later (#379). A fetch that began for one of those two is not stopped for another, so a top of the
  queue that flips back and forth cannot keep restarting it. A
  paused preload element did not keep its bytes: Chromium suspends it after about 15 s idle and its media cache drops
  all but the first 32 KiB, while `readyState` still reads 4. Played, such a track sounded for a second, asked the
  worker for the rest and waited 12-23 s behind the page's own requests for one of the browser's six connections. A
  held track starts with no request. A track to start that is not held yet starts at once from the worker's address,
  as before #346, and its whole-file fetch stops (#379): waiting for its bytes made a skip take seconds while the
  worker was busy picking the next track. A file over 96 MiB, a file past 512 MiB held in all, or an answer
  that is not the whole file (not 200, or fewer bytes than its Content-Length), plays from the worker's address as before;
  a failure there reads as before (H2), and a failed track gets a new element when it is chosen again and starts from the worker's address. A track no
  longer prepared has its fetch aborted and its memory let go; a page replaced in place aborts the older page's
  fetches and fetches what is not held yet itself, and a source once given to an element never changes (H9) (`test_player.cjs` `testTracksPlayFromMemory`).
  The whole remaining tail opens separately (README).
- A track end that the page did not start early (below) has no track left that plays on, as a skip has (2.3). A
  held file that sat paused for minutes took 0.2-0.7 s to sound after `play()` in the window (`worker.log` `audio_ms` at `cause=end`), so three seconds before the
  current track ends the next track's held file plays at -80 dB (`WARM_VOLUME`; not muted, since Chromium can give a
  muted player no audio output) and pauses at its start as soon as it sounds, or after 2 s; the volume owner does not
  count it as sounding, a new gain leaves it unheard, and a newer page waits for it before taking over. At the end
  it starts awake. If the end comes first, the file is simply played, heard, from its start. A file that is not held
  does not wake, since that would start loading it (#452, `test_player.cjs` `testTracksPlayFromMemory`).
- Even awake, a held file took 0.3-0.5 s from `play()` to `playing` in the live window at every track end
  (2026-12-31), so the end does not wait for it. The page measures that time at each start of a held file
  (`startLatencies`, the last five, handed to a newer page) and starts the next track the median plus 50 ms before
  the current one ends, at most 1 s (`endLeadMs`, `leadNext`, `endEarly`). It is reported as an end, heard to its
  last second (its `played` ranges reach the duration, so `local_audio.finish` keeps it as a full listen), and runs
  as a skip's hand-off (2.3): the ending track plays on until the next one sounds and stops in that moment, so the
  end loses at most that much of its tail and records no silence. A skip press in that moment is kept and skips the
  next track once it sounds (#479), so the listener hears a fraction of a second of it. A track moved back meanwhile
  waits for its new end; a skip, a pause or a newer page first leaves the timer nothing to do, and the track sets it
  again after an undo or a resume; a next track that is not held, also one that changed meanwhile, or a page that has
  not started a held file yet, ends as before (#452, `test_player.cjs` `testTracksPlayFromMemory` (12), the guard's
  natural end).
- `/api/audio` answers a Range request with at most 1 MiB (`local_audio.RANGE_CHUNK`), a request without Range with
  the whole file. Chromium stops reading a paused preload once it holds about 3 MB; sent the whole rest of a long
  file, it kept that connection for about 15 s, and with two connections taken by the long polls the next track's
  request waited in the browser. A 1 MiB answer is read to its end (`test_audio_ranges.py`, #290).
- The window's own reads take turns on one connection, in the order asked: the blocks' `host.api` reads (stats,
  jev-usage, resources, track-media), the blocks check (`/api/ui-blocks`) and the dev panel. Chromium opens six
  connections to the worker, two are held by the long polls (`/api/cmd`, `/api/volume/state`), and with a slow worker
  these reads wanted four more, so `/api/next`, the event chain and the audio waited in the browser. The media read
  for the track on show goes to the front; each caller keeps one read open and skips a tick meanwhile. A read not
  done 20 s after its turn began is aborted; a request with a body (a click) and the playback requests do not wait
  (`test_player.cjs` `testWindowReadsTakeTurns`, #364).
- Idle preparation expands new audio without changing the committed queue. The library does not count toward the
  new-audio target. A full idle reserve starts no more downloads (`test_play_queue.py::idle_*`, `library_does_not_satisfy_battle_new_audio_target`).
- If no new files are ready, a previously saved, never-disliked library track plays (`retained_fallback_keeps_soundcloud_supplemental_and_excludes_playing_track`).
- Full-queue requests do not call the recommender or the downloader (`full_queue_requests_do_not_invoke_recommender_or_downloader`).
- The worker's background reserve pass (`local_audio.maintain`, every 2 s) yields to the page (#87). It waits while
  the worker picks its first track (no answer to `/api/next` yet, at most 90 s after the start), skips its turn while
  a selection holds the selection lock, and, with Drive as the only store, waits while the Drive sign-in is expired,
  because then it could only queue prefetches that cannot download. A worker with no page tops up its reserve once the
  90 s are over (`test_preparation.py::ReserveLoopYieldsTests`).

---

## 4. Learning signals

### 4.1 Reward (retention.py)

- `reward = 2·min(1, ln(1 + dwell/10) / ln 13) − 1`: 0 s → −1, 5 s → −0.67, 30 s → +0.12, 60 s → +0.57,
  ≥ 2 min or heard to the end → +1. A second skip press (thrown away) caps at −0.6. A first skip with a jump
  costs 0.2 (`retention.py` docstring).
- **M49 late penalty decay:** beyond 30 % heard, negative scores shrink by `((1 − heard)/0.7)³`
  (50 % → ×0.36, 70 % → ×0.08) (`test_dislike_decay.py`).

### 4.2 Dislikes (`/api/rate DISLIKE`)

- An early dislike reaches YouTube Music. A dislike after 70 % heard stays local. A like is always sent
  (`test_dislike_decay.py::early_dislike_reaches_youtube_music`, `near_end_dislike_is_kept_local_only`, `late_like_is_still_sent`).

### 4.3 Suspected misskip (M54, misskip.py)

- No audio range played → suspicion 1.0. Skipped while still silent at a known onset → 0.95. Less than 250 ms of
  audible sound → 0.9, falling to 0 at 1000 ms. Without a measured onset, a short dwell is not a misskip.
- At suspicion ≥ 0.5 the negative score is multiplied by (1 − suspicion), no dislike is sent and the track is
  not remembered as disliked (`test_misskip.py`).

### 4.4 Forecast correction (bet_forecast.py)

- The stake at airing time is frozen. A confirmed terminal event teaches the signed error once. A missing start
  bet cannot be supplied later. Exploratory replays have their own forecast. An interrupted result can retry
  without double learning (`test_bet_forecast.py`; `play_history_keeps_forecast_at_airing_time`).

### 4.5 Openings and strong moments (intro.py, highlights.py, section_audio.py)

- Ready files get acoustic signatures (timbre, dynamics, pulse) over 0.12, 0.25, 0.5, 1, 2, 4 and 8 s prefixes and
  up to three marked transitions. A similar heard prefix is rewarded without using unheard sound. A sub-second
  exploration hold is a small positive signal. An ordinary exploratory skip does not reward its sound
  (README "Звучание первых секунд"; `test_intro.py`).
- Sections: periodic attacks mark an entry, a repeated phrase marks its return, silence or steady audio has none
  (`test_section_audio.py`; `docs/strong-moments.md`). Scales to 40 k tracks (`test_many_ids.py`).

### 4.6 Session mood (session_mood.py)

- Recent audible choices in this profile set the current direction. Repeated quick skips give a baseline for a
  real hesitation. Only the audible prefix votes. A skip keeps an explicit like and durable weights. A guest does
  not inherit the owner's session (`test_session_mood.py`).

### 4.7 Volume as feedback

- The volume flow makes the likes: a hand raise of the Windows volume of 0.5 dB or more while the music sounded, and
  every volume-key tap that raised. The owner records each with its source and dBs, the second in the track and the
  queue occurrence of the track that sounded, from the page's report (#319: never the next track that has not
  started); `delta` is NULL (`test_owner.py::test_likes_are_recorded_off_the_owner_thread_with_source_and_dbs`,
  `test_volume.py::test_record_like_writes_the_new_columns`, `test_player.cjs`
  `testVolumeMomentNamesTheSoundingTrack`). An older page's `POST /api/volume-event` is recorded only while the owner
  follows (`test_volume_routes.py::test_volume_event_is_dropped_while_leading_and_recorded_while_following`,
  `test_volume.py::test_volume_change_keeps_the_second_in_the_track_and_the_occurrence`).

### 4.8 Audio features (audio_features.py)

- Every freshly prepared file is analysed (PANNs tags and embedding, CLAP embedding, whole and first 30 s) before
  its staging copy is removed, and so is every recording the recommendation archive stores on Drive, while its bytes
  are in memory (#174; `test_recommendation_archive.py`), while the analysis queue is less than half full. The selection reads the
  CLAP vectors (6). Submission never blocks and counts dropped work. Missing models disable the module
  without errors (`test_audio_features.py`). `audio_features.py backfill` processes the Drive archive (#476):
  downloads on threads, decoding and CLAP inputs in below-normal-priority CPU processes, the models in the main
  process; at most workers*2+processes recordings are ahead of the models, so its memory stays bounded. It writes an
  optional progress JSON (a write that meets a reader is skipped) and stops after 50 failures in a row or when its CPU
  processes are lost. `--clap-only-ok` stores CLAP alone without the PANNs checkpoint; such rows are measured again
  once the checkpoint is there. Played tracks come first, then the pool the selection picks from, then the rest of
  the archive, newest first. Every two minutes it also asks which tracks the player needs now (the latest plays,
  the play queue, the options last offered, and tracks archived since the start) and measures those next.

### 4.9 Jev labelling (jev_mood.py, jev_tasks.py, codex_planner.py)

- With `TYPESAFE_API_KEY` and the opt-in file `auth/jev.enabled`, a background job sends public track fields
  (title, artists, genre, tags, measured opening numbers) for character and energy labels. "Unknown" is allowed.
  An unknown outcome stays `pending` and is not repeated automatically. Usage is summed (README "Джеф";
  `test_play_queue.py::jev_*`, `codex_*`).

---

## 5. Platform feedback (feedback.py, sc.py, spotify.py)

- After a heard interval of at least 1 s, history goes to known exact copies on supported platforms. The page
  shows confirmed, sent without confirmation, failed, or unsupported. A start or a sub-second play does not
  report a listen (`test_feedback.py`).
- Explicit likes reach only exact, verified same-version copies. Equal names with a duration mismatch do not
  mirror feedback.
- Provider failures record only type and code. A failed read-back does not claim that the write failed.
- Spotify gets ratings through `me/library` but no history for local files (`test_recovery.py::spotify_rating_uses_uri_library_endpoint`).
- **Scope today:** only YouTube Music receives feedback (`platform_scope.py`; `test_platform_scope.py::feedback_reaches_only_youtube_copies`).

---

## 6. Selection (as on main; being reworked in parallel)

- `retention.pick()` scores each ready candidate from:
  - Thompson-sampled "arms" (genre family, platform, origin, artist), prior 0, uncertainty 1/√(n+1);
  - session pull and push: similarity to the last moves (text embedding plus families), the newest counting most;
  - history kNN: look-alikes of tracks held long or dropped fast;
  - opening/intro similarity, session mood, Jev mood, forecast calibration;
  - a small tie-breaker from pool rank.
  After fast skips it explores more; after a long hold it stays close (`retention.py`; `test_play_queue.py`).
- Live selection is `source_only` (`player.selection_mode()`): `retention.pick_by_source()` ranks the candidates by
  the rewards of earlier plays per source, source kind, parent shelf, pool source and artist, and the exploration
  options start from the best proven sources (`retention.top_sources()`). These play totals stay in memory (#83). They
  are read whole once, at worker start or by the first pick, on a read-only connection and without `music._lock`.
  Before each pick, keyed reads add the plays rows recorded since, so a pick counts every play, the latest included.
  A whole read in the background, at most every 5 minutes, brings in what changes without a play: a played track's
  new source links or shelves, its pool row, a source's title. An emptied or replaced `plays` table is read whole
  again. The picks are those a whole read gives (`test_source_selection.py`).
- **Sound of the session (#174):** on top of the sources, the whole-track CLAP vector (4.8) of each candidate is
  compared with the session's latest plays (up to 10, back to a pause of 30 min, unheard skips left out). Vectors are
  centred on the archive's usual sound (the mean of about 1000 vectors read at random points of the videoId order,
  sampled again every 30 min; none below 50), so likeness means closer than usual, also for a lone committed track.
  The vectors are read by a background thread on its own read-only connection, never under the selection lock (a
  keyed read took about 30 ms on the owner's 14 GB database); a pick uses what is known, the next one has the rest.
  A database in memory is read at once. Each play pulls toward
  its sound by its score (a kept track pulls, a skipped one pushes), the newest counting most (×0.7 per older play);
  the result, at most ±0.5, is added to the source score, and `why_pick` says «звучит как дослушанное» or «звучит как
  пропущенное» from ±0.03. A track or session without measured sound, or an unreadable record, gets nothing
  (`test_sound_selection.py`). On the owner's 1381 plays (2027-01-01) the bench (`selection/bench.py`, models
  `clap_session`, `source+clap_session`) found: on 590 plays with measured sound, the sources alone ranked kept
  above skipped with AUC 0.73 (0.56 within a session), sources with the session's sound 0.79 (0.61), with the
  sound learning about half the sources' weight.
- **Each next track probes by sound (the owner, 2027-01-01, #507).** The listener skims to find a "wave", so each
  option `/api/next` sends carries `sound_near`: how alike it sounds (the same centred CLAP likeness, -1..1, three
  decimals) to the session's latest plays, the page's latest 8 plays (`recent`, which reach the worker before their starts
  do), the current track and the other options (`retention.sound_near`, vectors
  from memory only; a broken record sends none). On the page, the choice among prepared options (`exploratoryChoice`,
  `recentMoodScore`) weighs each remembered reaction by the likeness of sound first (counted as four labels, doubled
  and held to ±1), then the text distance, artist and mood labels. A manual skip weighs by the time heard up to the
  key press (2.2) against the median of the listener's latest skips (a hold longer than usual pulls toward its
  sound, a faster skip pushes away), a track heard through or liked counts 1. The skip is remembered at the press,
  before the next track takes over, so the choice of the track after it already weighs it; a skip taken back forgets
  it. The track on show next still plays as shown (H1) (`test_player.cjs` `testNextPickProbesBySound`;
  `test_sound_selection.py`).
- `diversity.py` selects nothing itself. It reads a track's style from its text (genre families, a text embedding
  cached in table `temb`, origin, artist) and gives a 0–1 distance between two tracks, which `retention.pick()` uses
  for the session pull and push. `diversity.probe_distances()` adds opening sound and Jev mood to the distances
  between the prepared next tracks and the current one, and `/api/next` sends them to the page. With no committed
  track next, while the queue is hidden or in a skip burst, the page prefers the prepared track farthest from the
  current one among options of close stake (`test_player.cjs` "Among close bets the immediate choice maximizes
  difference";
  `test_diversity.py::every_function_has_a_caller`).
- Personal libraries (likes and saves weigh more than playlists and history) guide stakes without creating plays
  (`personal_library_guides_bets_without_creating_plays`; README "Каталог метаданных").
- Content filters (`music.py`): earliest known release 2022 or later (any earlier evidence excludes), no
  distracting vocals, no covers or old reissues, no sleepy background, at most 3 per artist
  (`test_recovery.py::modernity_*`, `vocal_facts_*`, `titles_reject_old_reworks_and_sleepy_background`).
- **Gap:** owner's goal (2026-12-06) is music fitted to the current task and mood. The only signals are the current
  track, the last skip and volume raises. Open PRs #40 (source-only selection), #43 (bench), #41 (source priors)
  change this area.

---

## 7. Sources and catalogue

### 7.1 Platform scope (M66, supersedes M50)

- YouTube Music, Spotify and SoundCloud are on by default; TikTok is opt-in. A platform that is off is shelved, not
  deleted: its history, likes, metadata and code stay, but no background source, account sync, download or feedback
  contacts it. `MUSIC_PLATFORMS` picks the platforms, e.g. `MUSIC_PLATFORMS=youtube` or
  `MUSIC_PLATFORMS=youtube,spotify,soundcloud,tiktok`; an empty or unknown value means the default
  (`platform_scope.py`; `test_platform_scope.py`).

### 7.2 Feeds and channels

- Jobs that get turns (`sources/__init__.py` `ALL`): Spotify search, recommendations, saved tracks, top tracks,
  recently played, own and public playlists, artist catalogue; SoundCloud search, related, playlists; YouTube Music
  home and radio (`sources/feeds.py` `JOBS`); public YouTube Music charts, moods and releases; TikTok For You
  library sounds (`test_feeds.py`, `test_public_youtube.py`, `test_tiktok.py`). Only jobs of active platforms
  (7.1) run. The older YouTube Music modules (`sources/__init__.py` `YOUTUBE`: recommendations, user playlists,
  seeds, library, new releases, search tracks) stay importable but get no turns.
- Scheduler (`sources/__init__.py` `choose`, run by `maintain` in the worker): a cooled favourite cannot starve an
  available feed; an untried feed waits for its cooldown; after recent skips it rotates to the oldest available
  channel; it never repeats the last job when an alternative exists; frequent skips try TikTok early
  (`test_source_choose.py`).
- A feed answered 401, 403 or 404 cools down for an hour, 429 for its Retry-After (else 5 min), any other HTTP
  error for 5 min and any other error for a minute; after the cooldown it is tried again (`sources/feeds.py`
  `Job.step`). A SoundCloud bot check counts as a 403. SoundCloud search also cools down: an hour on 403 or a bot
  check, 429 for its Retry-After (else 5 min) (`sources/platform_search.py` `soundcloud_step`). A missing seed
  skips without a request.
- Public YouTube Music charts, moods and releases work anonymously (`test_public_youtube.py`).

### 7.3 Recommendation archive (recommendation_archive.py, audio_download.py, route_gateway.py)

- Metadata thread: YouTube Music Home every 15 min, mixes and explore every 6 h, charts 12 h, moods 24 h. Fresh
  Home is archived before older album backfill. Parent links of playlists, albums and artists are kept
  (`test_recommendation_archive.py`; `dev/recommendation-archive.md`).
- Audio thread: downloads come through `audio_download.py`, directly over the PC's own connection with no account
  cookies (the owner, 2027-01-02, #624): at most 2 at a time, 10 s between starts, and after a bot check or a rate
  limit no direct download starts for 30 min, doubling to 6 h (`tests/audio/test_audio_download.py`;
  `the_archive_downloads_directly_and_never_asks_the_route_service_by_default` in `test_recommendation_archive.py`). The local Request Gateway route API
  (default `127.0.0.1:18889`, pinned lease) is used only when `download_paths` names `route`, and a route that gives
  no lease falls through to the direct path. An uncertain lease keeps its request id across restarts
  (`test_route_gateway.py`).
- 4–48 concurrent archive workers (default 24), scaled by free RAM and upload rate, with a 256 MB in-flight byte
  budget (`adaptive_controller_scales_up_down_and_enforces_ram_byte_budget`).
- An unavailable video does not starve other candidates and is retried after an hour.
- Queued rows of a switched-off platform are left out by the query itself, so their backlog never blocks rows of
  active platforms (`queued_rows_of_a_switched_off_platform_do_not_starve_active_ones`).

### 7.4 Catalogue (catalog.py, catalog_sync.py, source_graph.py, recording_identity.py)

- `catalog_entity`, `catalog_observation`, `catalog_relation`, `catalog_latest`, `catalog_refresh`. Playlist
  versions keep exact order and repeats. Tracks share ISRC but keep provider identities. An empty refresh updates
  membership. Artwork uses the largest trusted image (`test_catalog.py`).
- Source graph keeps every discovery edge, history labels and likes (`test_source_graph.py`). The source scheduler
  reads that feedback: skips demote repeated sources but keep unexplored ones
  (`test_source_choose.py::skips_demote_a_feed_but_an_unexplored_feed_is_kept`).
- Each worker start links only the pool rows whose label has no historical edge yet, before the server answers:
  over a pool that is already linked it runs a few statements and writes nothing (#89;
  `test_source_graph.py::a_worker_start_links_only_pool_rows_whose_label_has_no_edge_yet`).
- Recording identity: full credits, version and duration must agree; a conflicting ISRC or missing duration fails
  even on equal names (`test_recording_identity.py`).

---

## 8. Audio acquisition and storage

### 8.1 Exact copies (local_audio.py)

- The audio platform is independent of the catalogue platform. An exact YouTube copy is preferred, then the
  original SoundCloud. A Spotify track plays only through an exact verified twin. A different mix, a twin without
  an artist, a remix, a wrong artist or an unofficial upload is rejected. The wrong YouTube recording id is rejected
  even at the same duration (`test_local_audio.py`).
- A primary failure lazily looks for an exact fallback in a separate file and keeps the catalogue id.
- A download is complete or rejected: FFprobe checks duration, previews and truncated downloads are refused, the
  byte budget applies before transfer (`truncated_download_is_not_accepted_as_a_complete_track`,
  `archive_byte_budget_reaches_downloader_before_transfer`).
- Shelved platforms never serve as download fallback (`test_platform_scope.py::downloads_never_fall_back_to_soundcloud_or_tiktok`).

### 8.2 Drive archive and RAM (drive_audio.py, audio_staging.py)

- Audio lives in a private Google Drive folder. Uploads are verified by server SHA-256, size and folder before
  registration. Equal bytes are deduplicated (`test_drive_audio.py`).
- Playback reads verified RAM buffers (128 MB budget, 32 MB per track). Old tracks are evicted. A slow prefetch
  does not block buffered audio.
- **Disk cache (2026-12-08):** every queued recording is copied slowly to `cache/drive-audio/`, nearest first
  (3 back to back, then +4 s per place, up to 60 s), 4 downloads per round, 4 GB budget, unqueued files trimmed
  first, damaged files dropped (`test_drive_disk_cache.py`).
- Drive is primary once every ready recording is mapped. Then there is no disk fallback, and a cloud failure is
  unavailable, never a local substitute (`test_local_audio.py::primary_cutover_*`, `cloud_*`).
- Expired sign-in shows a red row until a request succeeds, saying to sign in from the tray; the tray's «Google Drive»
  item posts `/api/drive-login`, never a click in the window (#563). The sign-in is the
  player's own code, no rclone (ADR-0003): consent in the browser answered on a one-time local address, the token
  renewed at Google's token endpoint, the login kept in `state/drive/rclone.conf`. A login without its own OAuth
  client says that the client file is missing (`authorization_failure_shows_until_a_request_succeeds`,
  `a_refresh_google_refuses_counts_as_login_expired_and_keeps_googles_words_out`, `test_drive_audio.py::SignIn`).
- Staging folders are owned. A normal exit removes them, an abrupt exit releases ownership, foreign or unmarked
  folders are preserved (`test_audio_staging.py`).

### 8.3 Library (completed listens)

- A track heard fully without skipping, by actual ranges (not an 80 % threshold), moves to
  `library/<artist — title [id]>/audio.*` with `source.json` and SHA-256. A seek gap disqualifies it
  (`test_local_audio.py::80_percent_or_seek_gap_does_not_count_as_whole_listen`).
- The move is journaled and retried on start. Existing library files and metadata are never overwritten
  (`retention_recovers_after_file_move_before_database_update`, `retention_never_overwrites_an_existing_library_file`).
  A move that cannot complete yet is retried from reads of the reserve at most once every 5 minutes, and completes
  once the obstacle is gone (`stuck_retention_is_retried_from_reads_at_most_once_per_period`).
- Pruning never deletes the queue, the current file, the library, explicit files or pending full listens
  (`prune_preserves_fifo_current_library_explicit_and_pending_files`).

---

## 9. Volume (volume/flow.py, volume/owner.py, player.html)

Source of truth: `dev/volume-flow.md` and `volume/flow.py` (the rules R1-R10 in its docstring; ADR-0009). Tests:
`tests/volume/` (the rules, the owner thread, the keys against it, the single writer), `test_volume_routes.py`,
`test_volume.py`, `test_windows_volume.py`, the `test_player.cjs` volume block, `tests/visual/volume.spec.mjs` and, on
the CI Windows runner, `tests/exe/test_volume_e2e_live.py`.

Heard level = Windows dB + player gain dB. The gain is ≤ 0 dB and ≥ −40 dB. The worker's volume owner (`volume/owner.py`)
is the only reader and writer of the Windows volume while the worker runs; it runs the rules of `volume/flow.py` and
publishes the gain, which the page it leads plays.

| Rule | Behaviour | Constants |
|------|-----------|-----------|
| V1 Drain | The gain falls by 0.04 dB (×0.995) per step, only while the music is audible. How often follows how loud the music is heard (the owner 2027-01-01, #583: a loud volume comes down fast, the quieter the slower): a step every 10 s at 16 dB under Windows' 100% with the gain at 0 dB, twice as often for every 6 dB louder and half as often for every 6 dB quieter, between every 2.5 s (about 1 dB a minute) and every 20 s; every 10 s while the Windows volume is unknown. Each raise in the last 10 min adds that interval again, at most every 2 min (R2). | `DRAIN_DB`, `DRAIN_MIN_MS`, `DRAIN_MAX_MS`, `DRAIN_REF_BELOW_DB`, `DRAIN_HALVES_DB`, `DRAIN_FAST_MS`, `DRAIN_SLOW_MS`, `RAISE_WINDOW_MS` |
| V2 Listener's level | A hand change of Windows settles 4 s after its last change, and counts only if the music sounded during it. A net raise of ≥ 0.5 dB is a like and makes the level the higher of the old level and what is heard (a raise never lowers it); a net lowering of ≥ 0.05 dB sets the level to what is heard. A change in silence only moves Windows: the gain comes down by it before the music sounds again, so it never comes back louder. One level per output device (R3, R7, R9). | `SETTLE_MS`, `RAISE_DB`, `LOWER_DB` |
| V3 No automatic Windows move | The player never moves the Windows volume by itself (the owner 2026-12-31, #442, ADR-0013): the Windows volume is the listener's maximum, and the gain stays at or under 0 dB. The only Windows sets are a tap's raise that needs Windows (V4) and, from keys older than #443 only, a held key's step (V5). Until #442 Windows returned to 50 % by 0.5 dB steps every 2 s, each made up by the gain (R4). | `tests/volume/test_flow_invariants.py` (R4) |
| V4 Volume key | The level is the most the listener wants to hear (the owner 2026-12-31, #354). Under it each tap adds a third of what is left up to it: `heard' = heard + (level − heard)/3` in linear terms, never past it, and all the way when that third is under 1 dB (`TAP_MIN_DB`), too little to hear. Within 1 dB of the level counts as at it. With a sound card whose steps are coarse, a tap under the level takes the fewest whole steps that make 1 dB if they still end at or under the level, and otherwise counts as at the level. At the level a tap raises the level itself the same way toward the system's top, Windows 100% at full gain, and what it made heard is the new level: the gain's part at once, the Windows part once its set landed. The gain rises first; Windows takes only what the gain cannot. A tap is a like of what really rose (the gain's part and the Windows part as far as its set landed). While nothing sounds it does nothing. With nothing to raise (the gain at 0 dB and Windows at 100% or out of reach), or when its Windows set did not land (or was never seen to land) and nothing else rose, it answers `no_room` and records no like; a set nobody saw land may still have raised Windows by about the part asked, or by up to one rounding of the sound card more, and none of it is liked; under the level whatever that puts over the level comes off at the next known reading (R7), and at the level that reading raises the level by what rose. While the music sounds but the owner cannot read the Windows volume (a failed read not read again yet, an earlier set nobody saw land, no Endpoint), it raises nothing and answers `windows_unknown`, never `silent`, unless Windows was last known muted: a failed read keeps the last mute state known, so a tap while muted or paused answers `silent`, also after an unmute whose read failed, until a reading comes. The owner answers a tap once its set's result is in (R5). | `AT_LEVEL_DB`, `TAP_MIN_DB`, `Flow.key_up`, `Flow.tap_said` |
| V5 No hold to lower | The volume key only adds (the owner 2026-12-31, #443): a press of 500 ms or longer does nothing, and the listener lowers with the Windows volume (section 10). Until #443 a hold lowered Windows 2 points about every 90 ms; the owner still serves a hold from keys older than #443 (`voldown` about every 90 ms, `volcancel` at the end, a hold with no `voldown` for 150 ms ends, R6), and it is the listener's lowering, so V2 applies. | `keys.py` `TAP_MAX_MS`; `test_keys.py` `test_a_long_press_of_the_volume_key_does_nothing`; `HOLD_STEP_PCT`, `HOLD_EVERY_MS`, `HOLD_LEASE_MS` |
| V6 Persistence | The gain, the levels, the raises and the drain time live in the page's `localStorage` (`adhd-player.volume-flow`, never renamed), written only by the page the owner leads or led last. The owner re-reads them from the page's report each time it starts leading, so a new run never starts louder; the worker keeps no volume file. The store also holds the Windows dB and the device the owner last published: the first lead entry after a worker restart keeps what the page was playing while Windows still reads that value on that device and the page says the music sounds, until the next silence (R7). The live UI swap hands them over (2.6). | `VOLUME_STORE`, `Flow.adopt` |
| V7 Mirror | The page holds `GET /api/volume/state`; the owner's Endpoint callback wakes it at a change of Windows, and a sanity read every 5 s catches a missed event. Unknown volume answers at once. An older page holds `/api/volume-wait`, which the owner thread wakes the same way. | `test_volume_routes.py::test_the_current_token_waits_for_the_next_publish`, `test_volume_wait_wakes_on_a_change`; `test_owner_endpoint.py` |
| V8 First look | With no level known for the output device, the first moment the music sounds with no gesture open makes what is heard the level (R8). | `Flow._first_look` |
| V9 Guest | A guest plays the handed or stored gain and never changes it (never louder than the listener's level); a preview keeps the stored gain and draws no scale. Neither reports, writes the store or is led. | `GUEST`, `PREVIEW`; `testVolumeGuestAndPreview` |

Lead and follow: the owner leads the active page (`page_bus.py`, the one that gets the key commands) once that page's
latest report on `POST /api/volume/page` says protocol 2, it is not leaving, and its generation was not replaced.
Otherwise it follows: an older page runs its own flow through `/api/volume`, and a protocol-2 page that is not led
keeps the gain it plays (while the owner leads another window, that window's gain). The page reports what sounds (`moment`: the track that sounds, its queue occurrence and
position, never the next track that has not started, #319) and the gain it plays, at once on a change and every 5 s
while the music sounds (`testVolumeReportCadence`, `testVolumeMomentNamesTheSoundingTrack`). Against an older worker,
whose owner routes answer 404, the page plays its stored gain, draws the scale from `GET /api/volume`, and a tap
raises the gain alone and reports `/api/volume-event` as before; it never sets Windows (`testVolumeCompatMode`,
`tests/volume/test_one_writer.py`). Every decision of the owner thread is a line in `cache/volume.log`.

The scale (bottom edge, no labels; since 2026-12-31, #329): one light 4 px line in a 16 px strip, the mirror of the
playback line at the top, on one axis, the Windows volume 0–100 %. Bright amber = heard; muted blue on to the
Windows volume = what the player's gain holds back; a faint track to 100 %. A short light tick standing on the line =
the listener's level; a light-blue dot under the line marks 50 %, where Windows used to return to (#461 takes it out). It is drawn from the owner's
state (`testVolumeScaleFromState`). Not draggable, no in-page slider. No CSS gradients (a test forbids them). The
visual claim "the volume scale is a light line along the bottom edge" keeps it at most 16 px tall.

`desktop/windows/volume.py`: master endpoint volume through pycaw, as 0–100 and dB, clamped to the device range,
COM initialised once per thread (`test_windows_volume.py`). Its `Endpoint` class (compare-and-set, own changes told
apart, the default device followed) is used by the owner thread and nothing else; the module-level functions and
their change watch serve the old routes only when no owner runs.

Open: **M60** boost beyond Windows 100 % (#25), **M64** scale design (#24).

---

## 10. Keys (desktop/windows/hotkeys/keys.py)

- Raw Input listener; keys pass through to other apps. A key counts only when tapped alone, so Ctrl+C never
  reaches the player. Auto-repeat is one press. Other keys do nothing (`test_keys.py`).
- Defaults: **left Ctrl = volume**, **right Ctrl = skip** (sides are told apart).

| Key | Tap | Hold |
|-----|-----|------|
| Volume | `volup` to the worker → V4, and nothing else: no Windows volume key presses, so no Windows flyout (#278). The keys' corner label shows the answer's `said` for 0.6 s: `raised` «Громче», `at_level` «Это твой уровень» (only from an older worker: at the level the volume module raises the level, #354), `silent` «Музыка не играет»; `no_level` «Это твой уровень» (the volume module leads and the music sounds, but it knows no level for this output yet: it raises nothing, and what plays now becomes the level, R8 of the volume flow); `no_room` «Громче некуда» (the music sounds, but nothing the worker could see rose: mostly the gain is at its top and Windows at 100%, or the music on another output, so further taps say the same; rarely the tap's Windows set failed or was overtaken by hand, and the next tap may raise, or was never seen to land, and the next tap shows no label until the volume module reads Windows again); `windows_unknown` no label (the music sounds, but the volume module cannot read the Windows volume now: a failed read not read again yet, an earlier set it never saw land, no sound card yet; it raised nothing and that says nothing about the music); any other (`forward`), none (an older worker) «Громче»; an answer with an `error` and no `ok` that says no page is open (409 `no player page open`, from an older worker or the volume module) and no worker at all «Музыка не играет»; any other error of the volume module (`busy`, a tap it never carried out; `failed`; `still at it`, which comes only after the keys' 4 s wait) says nothing about the music and, like no answer, shows no label. | Nothing (the owner 2026-12-31, #443: the key only adds; the listener lowers with the Windows volume): a press of 500 ms or longer is no tap, sends nothing and shows no label (a 0.4 s press is a tap). Until #443 a hold from 500 ms on lowered Windows (V5). |
| Skip | `altx` → 2.3, sent as the key goes down (#575: the owner wants a press answered at once; waiting for the release cost 125-150 ms), with `at`, the wall-clock ms of the key-down (#448: the page judges a quick second tap by the presses, #445); a second tap within 200 ms restores at +30 %, or where it is if it never stopped. Another key, or the volume key, going down while it is held under 600 ms (right Ctrl in a shortcut) sends `altxundo` with the press's `at`: the page takes the skip back, exactly where the track was, while its gesture is open (200 ms, 1.5 s while the window is hidden) or its press is kept for a track still loading; an `altxundo` that comes before its `altx` drops that `altx` (`test_keys.py` `SkipOnKeyDown`, `test_player.cjs` `testSkipOnKeyDown`). A key already held as right Ctrl goes down (Shift, then right Ctrl) still skips | 600 ms: `skimstart` with `at` (the press's own `at`, the one its `altx` carried, never worked out again: Windows ticks the wall and monotonic clocks apart), and `skimstop` with `at` (the key-up) as the press ends: a release, a release that never came (#261), or the volume key going down. The two go out from one thread, `skimstop` only once `skimstart` was answered, so a busy worker never hands the page a `skimstop` before its `skimstart`; each goes to the exe's key window first, like `altx` (#551), and the page keeps the first copy by `cmd` and `at`. The press already skipped as it went down: the page's skim takes that skip as its first step (no second step, and the dwell counts from it), and a `skimstart` that came before its `altx` makes the step and drops that `altx`, also once the hold has ended; while the window is hidden such a hold pauses and drops it too. While the window is hidden the hold takes the press's skip back, then pauses or resumes (#575). A page's claim to skim lasts until a poll without `skim=`. The page skims through tracks while its window shows and pauses or resumes (2.5) while it is hidden (#544). A page that cannot skim gets `pausetoggle` from the worker instead; a worker older than #545 answers without `to`, and then the keys send `pausetoggle` themselves and no `skimstop`. The corner label says «Пауза / продолжить» while the key is held, or for 0.6 s after a late answer, when the answer says the page got `pausetoggle` or last said its window was hidden (`test_keys.py` `SkimHold`, `test_skim_commands.py`). |
| Both together | The player window shows at once; a countdown bar runs 1.5 s; then press the new volume key and the new skip key; the window hides and the keys work at once. Esc, or letting go of either key early (also after holding the skip key to skim or pause), changes nothing: a reassign follows only 1.5 s of both keys held without a break (#261). | |

- The worker's volume module does the change (#280); its answer carries `"volume": "owner"`. The keys never set the
  Windows volume themselves, also not when the answer lacks it or no worker listens (#443,
  `test_one_writer.py` `test_the_keys_never_set_windows`).
- Another key, a mouse button going down or up, or the mouse wheel while the volume key is down cancels its tap. A
  key or a mouse button already held as the volume key goes down (Shift+Ctrl, Ctrl during a drag) makes that press a
  shortcut too: no tap. Such a key counts only when the real keyboard shows it down,
  so a key whose release never came cannot block the volume key. Raw Input hears the mouse only while the volume key
  is down; while its tap is live, every tick also looks at the five mouse buttons through `GetAsyncKeyState`,
  which catches a click of a tick or more that Raw Input did not report (`test_keys.py` `Mouse`). The skip key keeps
  its rules.
- Over administrator windows the helper hands over keys only (ADR-0008), so Raw Input hears no mouse there: Ctrl+click
  there still raises, unless the keys can read the
  mouse buttons over that window and the click lasts a tick or more. Whether an ordinary program can read held keys and
  mouse buttons while an administrator window is in front is measured on the CI runner and written to the run's log
  (`test_keys_admin_live.py` `what_an_ordinary_program_reads_*`).
- Every command goes out on a thread of its own, so a slow answer never holds back the next tap, skip or pause
  (`test_keys.py` `Sending`). The volume owner still takes `voldown {hold, n}` and `volcancel {hold}` from a keys
  process older than #443 (an exe whose keys were not restarted yet): it ends any open hold on `volup`, keeps the last
  16 ended ids, compares them for equality only, since such keys start them from the wall clock in ms, which can step
  back, and answers a `voldown` for one of them `said: "ended"`, any other `said: "lowering"`
  (`test_keys_contract.py`).
- Every timer tick (about 30 ms) the keys check the keys they think are down against the real keyboard
  (`GetAsyncKeyState`). A key the keyboard has shown down and then shows up on two ticks in a row, without its
  release event (released over an administrator's window or on the secure desktop), is forgotten: no tap, a reassign countdown stops if the key is one of the two player keys (#261), and the
  reassign does not start on a tick where the keyboard shows a player key up (the next tick has it held again, or
  forgets it). A player key that is left or right Ctrl counts as shown down from the press Raw Input hears, since the
  keyboard state knows both by those codes: so one let go within a tick of an administrator window or a secure
  desktop coming up is forgotten too. Any other key the keyboard never showed down (a reassigned key it may know by
  another code) works as before. A key the administrator helper hands over (ADR-0008) is checked only
  once the keyboard has shown it down while it is handed, or once Raw Input hears a key itself (then no administrator
  window is in front), since the keys may not be able to read the keyboard over an administrator window. On the CI
  runner they cannot: an ordinary program there sees neither a held key nor a held mouse button while such a window
  is in front (`test_keys_admin_live.py` prints it). Until then a held key's auto-repeat, which the helper hands over
  too, shows that it is held: a handed volume key that is the key pressed last and gets no key_down for 1.1 s is
  forgotten. With the usual keyboard settings the first repeat comes within 1 s and the next ones faster; slower ones
  (Filter Keys with a delay or rate of 1.5 s or 2 s, or no repeat; a keyboard at its longest delay) forget the key
  after 1.1 s there, and a handed key_down less than 2.5 s after the last one, with no release and no other key in
  between, takes the press up again with no tap, so its release raises nothing (`test_keys.py` `SlowAutoRepeat`). A key
  pressed earlier does not repeat, so the both-keys countdown is left alone; and a key_down of a handed key that is
  still down after another key went down is a new press, its release having been lost. A key forgotten while the
  helper's first repeat had not come yet (an administrator window came to the front before the auto-repeat began)
  goes on as it was when a handed repeat or release comes less than 1.1 s after its last key_down and no other key went
  down in between: a tap stays a tap, and a release that comes after 500 ms or after a pause would have started does
  nothing (`test_keys.py` `ReleaseNeverCame`). A handed key the keyboard shows up when
  Raw Input hears a key is forgotten at once, before the heard key counts, so a lost release of one player key never
  swallows the next heard tap of the other (no two ticks of grace: the helper posts its release as a message, which
  Windows hands over before keyboard input).
- Saved per Windows user in `state/hotkeys/<domain>_<user>_two-keys.txt` as `volume,skip` virtual-key codes.
  A change to the file applies within 2 s without a restart (`test_keys.py::settings_file`).
- The worker starts one copy, replaces the old AutoHotkey script, and restarts keys after an update changed
  their code (`test_desktop.py::keys_start_once_and_replace_the_old_autohotkey_script`, `keys_started_before_an_update_are_restarted`).
  An update used to write every file anew (until #397), and a new exe's unpack still does, so the code decides, not
  the file times: the keys write which code they started
  with (a digest of `keys.py` and `desktop/windows/volume.py`, which the keys loaded until #443 and which stays in the
  digest so that both sides compute it alike) into `cache/keys-code.json`, and an update that leaves
  both files as they were leaves the running keys alone; keys that wrote no such stamp (older copies) go by the file
  times (#339, `test_desktop.py` `KeysRestartOnlyForNewCode`).
- The worker checks that the keys run at most every 30 s, also while an open page keeps the style model waiting,
  and at once when their code's files changed: each check lists every process on the PC (`test_worker_keys.py`), and
  skips one it cannot read, such as one that is exiting (#359, `test_desktop.py` `KeysScanSkipsUnreadableProcesses`).
- `cache/keys.log` tells a key that "does nothing" apart (#340): every tap of the volume key (`tap volume: said
  raised, 140 ms`), of the skip key (`tap skip: ok, 35 ms`) and every pause (`pause: ...`) leaves one line with the
  worker's answer (`no worker`, `no answer`, `error ...`, and `no volume module` when an older worker or no volume
  module answered a volume command) and how long it took. A press of the skip key that ends without a tap leaves one line with why (#440): `press skip: no tap,
  another key (0x41) went down while it was held`, `... both player keys were down`; the volume key leaves none, since
  every Ctrl+C would, and a long press of it leaves none either. So a skip press with no line never reached the keys (Windows gave it to an administrator window
  without the helper, or another program took it first), a volume press with no line never reached them or another key
  or the mouse cancelled it, and a line with `no answer` or a long time says the worker was too slow. Since #470 a
  player key the keyboard shows down on two ticks in a row with no key event for it leaves `press skip unheard: the
  keyboard shows it down, but no key event came (in front: <program>)` (another program took the press before Raw
  Input), and a program run as administrator (or whose rights the keys cannot read) coming to the front leaves one
  line, at most every 10 minutes per program, saying whether the administrator helper hands the keys over or is off
  (then: turn it on in the tray menu) (`test_keys.py` `UnheardPresses`, `FrontLine`). At 1 MB the file moves to `keys.log.1` (`test_keys.py`
  `TapLog`, `KeysLogFile`, `test_a_skip_press_that_ends_without_a_tap_says_why`).
- **Gaps:** README "Сохранённое поведение" and "Как сменить горячие клавиши" still describe
  Alt+X / Alt+C / Alt+V and a three-key AutoHotkey rebind (PR #51 rewrites the README). A settings file with a third value (an older pause key) is read for two keys only.

---

## 11. Interface (player.html)

### 11.1 Two layouts with hysteresis (Dec 2026)

- **Playlist** when the window is as tall as the screen (within 48 px) but not as wide (docked at the edge).
- **Timeline** when the window is wider than tall.
- Any other size keeps the current mode (`listLayout`; `test_player.cjs` layout cases).
- The tray's «Вид окна» (#564) can fix either layout at any size («Шкала времени», «Список»); «Сам, по форме окна», the
  default, is the rule above, starting from the layout on show. The exe keeps the choice in `state/display-mode.txt`, tells the page before its scripts
  run (`ADHD_DISPLAY_MODE`) and sends a change as a window message (`cmd: display`); a browser or an older exe leaves
  it automatic (`test_player.cjs` layout cases, `tests/desktop/test_exe_display_mode.py`).

### 11.2 Timeline

- Fixed scale 1.5 px per second. The current track is on the right, upcoming tracks to the left. Each track starts
  at full width and its column shrinks as it plays; the next takes the freed room. What does not fit is hidden,
  never scrolled. Ctrl+wheel zooms (steps 1, 1.5, 2, 3, 4, 6, 8); a plain wheel does not change the zoom; zoom is
  unavailable with one waiting track (`test_player.cjs`; `dev/check_timeline.py`).
- The timeline is a bar chart with a fixed pixel height: each track is a bar, the bottom is 0, and the top of the
  chart is the record of the listening session: the highest chance any track has shown on screen since the session
  began, so a bar compares with the session's best track (the owner, 2027-01-01, #501, refining #483's tallest bar on
  screen). A track the zoom pushed off the left edge or the finished current track never sets the record, but one
  set earlier stays. A pause of 30 minutes without playback ends the session, as in the worker
  (`retention.SOUND_GAP_S`); the list layout's playback keeps it going too. The record is kept in localStorage, so a
  new page version, a reload or a worker restart within the session keeps it. Bar height = the chance that the listener keeps the track (`keep_chance`:
  heard through or liked; the owner, 2026-12-31, #469). The worker fits it from the bet on the listener's latest plays
  (`retention.keep_fit`), because the raw bets ran about 20 points above what the tracks then earned: the slope from the
  latest 300 plays alike, the level from the latest ones, each weighing half as much as the play 15 plays newer
  (`KEEP_HALF_LIFE`, #537), so a skim that keeps almost nothing shows single digits within a few dozen plays instead of
  the share of the day before (`test_keep_chance.py`). In `source_only` a track whose bet rests on few observations
  (plays counted per source, pool and artist: `source_n`) shows nearly even odds: 50% with none, halfway to the fitted
  chance at `KEEP_EVIDENCE` (20) (the owner, 2027-01-01, #537: much uncertainty means 50/50). When a visible
  track has no chance (an older worker, fewer than `KEEP_MIN_PLAYS` plays), the whole chart falls back to the bet on
  the same scale, with a record of its own; at the start of a session one or equal bars reach the top
  (`test_player.cjs` `testBarsShowTheChanceToKeepATrack`, `testTimelineTopIsTheSessionRecord`,
  `testTimelineRecordOutlivesThePage`, `testBetGraphRescalesOnQueueGrowth`).
- Track colours from a fixed palette of 8 muted colours, unique among visible tracks.

### 11.3 Playlist

- Every card is 84 px high (gap 6 px). A shorter window shows fewer cards. Only a lone card that does not fit
  shrinks. The current card loses height in step with the time left, as if sliding up behind the top edge.
- A card's rows read from the top: the title with the artist after it, the clock with the status and the notice (the
  length, in a waiting card), the explanation, the parts of the bet. Rows wrap; the title and the artist share two
  lines at most, and a longer name ends with an ellipsis. A row that does not fit above the card's bottom edge is
  hidden whole, never cut, and so is every row after it, so the title of the current track stays until the card is
  lower than the title: after about 65% of a track for a title on one line in a 400 px window (61% from about 445 px,
  where its font stops growing), and never in the first quarter (the title's font grows with the window, so a
  two-line name goes at about 37% of a track in a 400 px window and 30% in a wider one). The title and the artist end
  2 px below their text's box, where the tails of g, j, p, y and the marks under ș, ţ, ç are drawn, so the edge never
  cuts them. The title's line goes with the title, ellipsis included, and a name the clamp shortens (a long title, or
  a long list of artists) is one row: the title and the artist go together, so the ellipsis never stays without its
  text. While the page flip turns the name in, the rows are read as the line lies flat. The card that says there is
  no track is fitted the same way and grows to hold its row of the clock, the status and the notice whole (#112;
  `ui/queue-view.js` `cardRowEnds`, `fitCardRows`, `clockRowRoom`; `test_player.cjs`; visual claim "nothing in the
  playlist is cut off").
- While the status line has text, the current card stops sliding out where the row of the clock and the status ends
  (measured, so a title on two lines raises it; 57 px where nothing can be measured) and goes on when the status is
  cleared. When that row ends lower than a full card (a title on two lines with a status and a notice that wrap), the
  card stands taller than 84 px while the status lasts. Informational texts (playing from the library, a Like, a
  restored track) hold it too. The notice holds no room (#113; `ui/queue-view.js` `clockRowRoom`; `test_player.cjs`;
  visual states "the listener pauses late in a track", alone and with a long title or a long artist).

### 11.4 Track card

- Adapts with container queries. As it narrows: the artwork gallery goes first, then details; title and choice
  factors move into one line; then only the stake number; then nothing. Short wide strips keep one line; thin tall
  strips turn the text sideways; below 16 px nothing is shown (`test_player.cjs`; `dev/check_column_layout.py`).
- Artwork: up to three verified images (release, recording, artist). A 48×32 image occupies at most 48×32 physical
  pixels at 1× and 2×. The largest file the picture's host offers is asked for (YouTube `maxresdefault`, YouTube Music
  544 px, SoundCloud 500 px), and the stored address when that one does not exist (`sharperArtwork`).
- The bar, the card and the line under the title say "Шанс дослушать N%" when the track has `keep_chance`. Without
  one the stake is shown as 0–100 points: raw 0 → 50, raw 0.2 → 60, not a calibrated probability. Arrows show whether each
  factor raised or lowered the stake (`stakePoints`, `choiceReasons`). `Opening` / `Excerpt` show acoustic factors.
- Small monochrome platform and source-type marks; tooltips give full provenance and the real audio source.
  Untrusted URLs never become links (`platformLink`; `test_player.cjs` "Untrusted URL cannot become a clickable platform credit").
- TikTok audio may be a fragment and is labelled as such.

### 11.5 Look

- Black and grey palette (`background:#090909`), own CSS and SVG. Reduced motion disables all motion.
  No CSS gradients. Specific animations are agreed with the owner first; since 2026-12-29 the owner leaves most of the
  design to the agents.
- Smooth (the owner 2027-01-01, #491): the window keeps 60 frames a second while a track plays with its videos and its
  screens glide, also with the CPU slowed 4× (`tests/visual/frames.spec.mjs`, job Frames of the Visual check). No CSS
  `filter` or `backdrop-filter`: the compositor applies one again on every frame it draws, and the card's clock and
  videos make it draw all the time. A blur is drawn into a picture once instead. At a track change the new track's
  video screens show their stills from its first frame (#504): while a track plays, once it has played 4 s, the page
  loads and reads the next track's video stills and cover, so nothing of them is fetched or read during the change.
  At a skip in the timeline the card slides from its old height to the new track's over 0.3 s instead of jumping
  (#520, the owner 2027-01-01: «всё должно плавно работать»): transform only, clipped at the chart's baseline when it
  comes from below; none under reduced motion or in the docked playlist.
- The current track's card shows the track behind its text (#264, `ui/track-stage.js`): a darkened copy of its own
  cover, blurred until none of its pixels can be seen (drawn into a canvas once, #491), tinted with a colour read from that cover; a track without a
  readable cover gets a colour from its
  artist and title. The chart bars keep their own palette. A new cover fades in over the old one in 0.7 s
  (agreed with the owner on 2026-12-30), and appears at once under reduced motion. Bright parts of a cover are darkened
  so that the card's grey text keeps a contrast of at least 4.5:1.
- Media screens (#266, `ui/track-screens.js`; the owner 2026-12-29, replacing the earlier "no automatic video"): the
  card's four corners hold a music video, a live performance, the lyrics and Genius notes, as far as the worker found
  them (`/api/track-media`). One screen is large at a time and the song's position picks it, in 12 s slots; nothing is
  clicked. While something is sung every second slot is the lyrics, and between them come a Genius note, when a line
  just sung has one, and the videos in turn. Large lyrics show the word being sung, the Russian line and the whole
  text; small ones the word alone. A Genius note that does not fit ends with an ellipsis.
  Videos and their still pictures fill their screens edge to edge and never show black bars (the owner 2026-12-31): the
  bars of each video, its own ones included, are measured on YouTube's still frames and cut off with what does not fit.
  Nothing is drawn larger than its source, in the pixels of the screen (the owner 2026-12-31, #408). A screen takes the
  largest still YouTube has (`maxresdefault`, else a frame in the video's own size, else the usual ones). YouTube's player is laid out at least 1280 px wide and scaled down to its screen, because
  YouTube picks a stream by the size of its player. A video replaces its still once its stream is sharp enough for its
  screen; after 8 s it is shown at the size it has, unless it has fewer than 360 lines and the still is sharper. A
  screen whose source is too small becomes smaller in its corner, and the text screens and a video beside it take the
  room; a card with room for one screen only shows a text instead when the picture would leave most of it empty.
  Videos are muted, follow play and pause, and appear once they really play. The change of the large screen glides over
  0.6 s (agreed with the owner on 2026-12-30). Reduced motion keeps one screen large and shows still pictures. A card
  without room (the docked playlist) or a track without media keeps its cover.
- Videos play in `/video` (`app/video.html`), framed from `http://localhost`: YouTube refuses many labels' videos to a
  page at `http://127.0.0.1` (error 150). It is the only page another origin may frame, and only this machine's pages.
- Page flip on a natural advance and a manual skip; undo turns it back; reduced motion shows none.

### 11.6 Algorithm panel (M73, #538)

- `ui/algo-panel.js`, under the timeline; hidden for guests and in the docked playlist while media screens show. It
  only reads: `/api/stats` (`listening`: the latest 15 plays with how long each was held, `sound.measured`: how many
  tracks' sound the picks know) and, through its host, the page's options, its latest skips and holds with the pull
  each gives (`rememberMood`), the score it ranks options by (`recentMoodScore`) and its chosen option.
- Every line is Russian (the owner, 2027-01-01, #538). Three columns: why the track on show (chance to keep it,
  which recent play it sounds like, the bet breakdown when there is one, the worker's reason, where it came from);
  how the listener listened (held time against their usual skip, the pull toward or away from its sound, kept count
  beside the chance on show); the sound (coverage, what pulls and pushes, the options in the page's order).
- The finish rate leads the panel (the owner, 2027-01-01, #566: the player's main job is that tracks are heard
  through): «Дослушано в этой сессии N из M (x%) · за сутки y% · за неделю z%», from `/api/stats` `finish_rate`
  (`retention.finish_rate`: of the plays that sounded, ended, skipped or Alt+X'ed, those heard through, outcome
  `done`; over the session up to a 30-minute pause, the last 24 hours and the last 7 days). `selection/bench.py`
  reports the same measure over the history, its last 7 days and its last session.
- A worker older than #538 sends no `listening`: the rated plays (`bet_history`) stand in. Rows that do not fit whole
  are left out (`fitRows`, #384, #423). Tested in `testAlgorithmPanel` (`tests/page/test_player.cjs`).

---

## 12. Windows exe and desktop adapter

### 12.1 Desktop adapter (desktop/)

- Interface: `NO_WINDOW`, `hide_child_consoles`, `single_instance`, `is_locked`, `lock_handle`/`unlock_handle`,
  `spawn_detached`, `open_player`, `ensure_hotkeys`, `keys_code_time`, `system_volume`, `set_system_volume`, `system_volume_db`,
  `set_system_volume_db`, `chrome_path`, `firefox_path`, `open_signin`, `system_programs`, `system_install`. Every backend offers all of them. OS-specific
  code lives only in the adapter. The portable backend has no global keys or volume (`test_desktop.py`).
- Autostart: `desktop/windows/install-startup.ps1` registers the Task Scheduler task "ADHD Player"
  (`ensure-worker` at sign-in and every minute).
- Chrome `--app` window with its own profile; falls back to the default browser without Chrome
  (`test_app_window.py`). PWA manifest in `app/`, no service worker, files served uncached.

### 12.2 Exe shell (desktop/windows/exe, M58)

- One exe, C# 5 compiled by Windows' own `csc.exe`, WebView2 window. It unpacks the player's code once into
  `player\` beside itself. A newer exe unpacks code over `player\`; data folders are never in the
  payload (`test_windows_exe.py`; `desktop/windows/exe/README.md`).
- **No Python inside** (ADR-0005, `Runtime.cs`, `desktop/windows/runtime_packages.py`, `test_runtime_packages.py`).
  The first start downloads the official embeddable Python 3.11 from python.org and the packages from PyPI into
  `player\runtime\python`, about 27 MB, and the window shows the progress. Every file is checked against the
  SHA-256 in `desktop/windows/runtime-lock.json`; the runtime is renamed into place only when complete. A Python
  that an older exe unpacked is kept. A Python installed on the PC is never used. The exe stays under 5 MB (CI).
- **No ffmpeg inside** (ADR-0002, `ffmpeg_tool.py`, `test_ffmpeg_tool.py`). The worker uses the copy in
  `player\runtime\tools\ffmpeg` when there is one, otherwise the system ffmpeg (5.0 or newer, with ffprobe and
  https). With none at all it installs the latest stable one without a question: through winget, or as a separate
  copy in the player's folder when winget is missing or fails. A system ffmpeg that does not fit keeps being used
  while the page's status row says so and the tray menu asks (#563): update the system one, put a separate copy into the player's
  folder, or leave it.
- **Autonomous:** the exe always runs its own worker from `player\`. A foreign worker (other root, seen by
  `/api/ping` root and pid) is stopped, and its data is imported once if the exe has none (`Migrate.cs`).
- Data folder = `<exe folder>\player`. Moving the exe alone separates it from its data.
- Own title bar (`Frame.cs`): track on the left; dock-right, minimise, maximise, close on the right. Close hides, the
  music keeps playing. Dock = 400 px full-height column at the right edge. The first launch opens docked; later
  launches restore `player\window.txt`. The docked window has no taskbar button.
- Tray menu (all non-web controls live here): show/hide, sign in to GitHub, YouTube Music (WebView2 window, cookies
  to `state/accounts/cookies.json`, which win over Firefox) and Google Drive; updates and auto-update toggles; start
  with Windows; open the player folder; quit. Hover shows the current track.
- **Self-update:** from GitHub Releases `exe-<sha12>` published by CI when the shell changes; the new exe starts with
  `--replace` and waits for the old one. The automatic swap waits for the worker's `boundary_at`, which nothing stamps
  since #368, so only the tray's manual exe update swaps it until the exe batch of #330 (13).
- Flags: `--background`, `--root <folder>`, `--extract-only`, `--prepare`, `--no-window [--wait N]`, `--replace`.
- **Gaps:** the style model (sentence-transformers, about 1 GB) is not
  downloaded, so style scoring does not run in the exe. The exe is unsigned.

---

## 13. Updates (updates.py)

- Two kinds of folder: a git checkout (`git fetch` every 10 min, `merge --ff-only`) and an unpacked exe folder
  (GitHub API with a read-only token from "Войти через GitHub"). A token update writes the commit of main the last
  check saw as a zip over the folder, so that check's restart decision fits what is written; a newer main waits for
  its own check, and an update asked for before the first check checks first (`test_updates.py::TokenUpdates`).
  Only files whose bytes differ are written, so an unchanged file keeps its modification time and the open page does
  not swap to the same code (#397, `test_updates.py::Zipball`).
- `KEEP`: `cache/`, `auth/`, `state/`, `library/`, `browser/`, `runtime/`, `webview/`, `models/`, `.git/` are never
  written (`test_updates.py::data_folders_are_never_written`).
- The other writer of that folder is a new exe. It always writes `runtime/`, and the player's own files only when
  it is newer than what the folder holds: a folder updated after the exe was built keeps its files and `.source-sha`;
  an exe older than the one that last unpacked there writes nothing (`desktop/windows/exe/Payload.cs`,
  `test_exe_unpack.py`).
- Settings in `state/update-settings.json`. Since #486 (the owner, 2027-01-01) the exe's menu shows only
  `aggressive`; the others stay in the file for whoever edits it, and everything installs itself with their defaults:
  - `auto_web` (on by default): commits that change only the page, app files, docs or tests apply at once; the open
    page swaps itself (2.6).
  - `auto_core` (on by default since #486): Python changes apply, and the worker restarts, at the player's start or at a quiet
    moment, never in the middle of a track and never at a track change (#368, the plan in #330; the owner hardly ever
    pauses, so the start is the main moment, 2026-12-31). The first check runs as soon as the worker starts, and
    again at each look while it fails in the first `BOOT_WINDOW` (no network yet). Both moments count from the moment
    the worker's server listens (`updates.serving`, after the database preparation, #89). At the start: a worker update
    found in the first `BOOT_WINDOW` (180 s) before any page has said its music sounds to this worker applies once the
    server has listened `BOOT_GRACE` (8 s), so a page that kept playing across a worker restart has polled again
    (it retries every 3 s); it is looked at once more after the download and before the first write, and a page that
    began to sound meanwhile leaves it waiting with nothing written. A guest page never says that it sounds, here as
    for the button. Known residuals until the page reports its pauses and the staged swap of #330: a first track that
    starts in the second or so between that last look and the restart is cut at its start; and a resume by the
    page's «Продолжить музыку» button (no key command, no start event) reaches the worker only with the page's next poll,
    up to 25 s later, so a quiet moment can still pass in that time (the button's own wait has the same gap). A quiet moment (`updates.quiet`): no page has said its
    music sounds for 60 s of awake time (a sleep, seen as a late look of the update loop, starts the clock again), the
    worker has watched for 60 s, no key command for 10 s, and every open page has said once to this worker that its
    music sounds and polled within 30 s; a page that never said so may play music it does not report, so it blocks
    the moment, and with no page open it is quiet (`test_updates.py::AutoCoreMoments`).
  - `auto_exe`: no longer read by the exe (#486). It swapped the exe when the worker stamped `boundary_at`, which
    nothing stamps since #368 (a track boundary is no safe moment, #318). Without `aggressive` the exe downloads a new
    release quietly and swaps it in when the listener quits or at the next start (#485); the exe has no manual
    update any more.
  - `aggressive` (off by default; the tray checkbox «Агрессивные обновления», the owner 2026-12-31, #444, rule U25 in
    `updater/rules.py`): every update applies as soon as it is seen, mid-track too. Main is checked every 60 s
    (`AGGRESSIVE_EVERY`) instead of 10 min; a page-only change applies whatever `auto_web` says; a worker change is
    downloaded, written and restarted at once, the button does not wait for the end of the track, a failed restart is
    retried after its back-off without waiting for silence, and the start counts as with `auto_core`
    (`updater/boot.py`). The exe swaps to a new release at once once its shell reads the setting (#444). The page
    still never runs against an old worker it does not fit: from the first write the old worker serves the held page
    (#455) until the new worker answers (`test_updates.py::AggressiveUpdates`).
- `/api/update` reports `versions`: `{"page": {"sha", "at"}, "worker": {"sha", "at"}}`, the commit the page runs (the
  held one while a worker update waits for its restart) and the commit the worker started with, each with when it
  began, in seconds since the epoch, for the tray (#444).
- The button ("Обновить сейчас", `POST /api/update {action: apply}`; exes since #486 no longer show it, older ones
  do) does not interrupt a track either (H9, #108).
  While a page has said within the last minute that its music sounds (each poll of `/api/cmd` while it does, and
  each track start; `page_bus.playing`), an update that restarts the worker waits for the next track boundary,
  whatever `auto_core` says, and is downloaded, written and restarted only then: written at once, the open page would
  swap to the new code and talk to the old worker for the rest of the track (#109). Once no page has sounded for a
  minute (paused, closed), the update loop applies it within 10 s (`after_silence`). With no music, and for a
  page-only update, the button applies at once (`test_updates.py::PressWhileMusicPlays`, `test_player.cjs`
  `testPollSaysWhetherMusicSounds`).
- A restart is needed only for worker code. Each changed file has a class (`updates.classify`, #393): none for what
  neither the worker nor the page loads (the exe's own sources under `desktop/windows/exe/`, whose new exe comes as a
  release of its own; `*.md`, `docs/`, `dev/`, `tests/`, `.github/`, `experiments/`, `test_*`, `.gitignore`,
  `.gitattributes`), page for what the open page swaps in place (`player.html`, `ui/`, `app/`), and worker for
  everything else, an unknown kind of file included. A moved file counts with both its paths (`git diff --no-renames`;
  GitHub's `previous_filename`), so worker code moved into `tests/` still restarts, and a compare that lists GitHub's
  most of 300 files may hide some, so it counts as unknown. So an exe-only or docs-only commit neither restarts the
  worker nor holds a page change back (`test_updates.py::Classify`). A token folder without a token reports it
  (`token_mode_needs_a_token_file`).
- A restart starts a detached helper, `updates.py restart <pid>`, and the worker exits. The helper runs while no worker
  does, so it never leaves the player without one (#374): it waits up to 180 s for the old worker's process to end and
  its `cache/worker.lock` to free, and starts nothing when the lock is still held after that (a worker runs); it holds
  the lock itself while it installs packages (`sync_packages`); it starts `music.py ensure-worker` as the exe does,
  with no std handle redirected (a hidden worker then writes its errors to `cache/worker.err` and keeps its child
  processes' consoles hidden), and waits for `/api/ping` to answer with this folder and the new pid, trying a start
  that exits with an error once more and never killing a slow one. A failure to look at the old worker or to open the
  lock file starts the worker anyway. It logs to `cache/update/helper.log` and never imports `music`
  (`test_update_helper.py`). A pid that Windows gave to another process after the old worker ended keeps the wait
  going for the whole 180 s.
- One error never stops the updater for good (#386). Each step of the update loop's round is guarded: an exception
  is logged and the next look runs. A token file that cannot be read clears the check's busy state like a network
  error. When the restart helper cannot be started after the new files are written (no thread for it, or its start
  fails), busy clears, the error shows in the update menu until the restart is tried again, and it is tried again
  while the player's start lasts or at a quiet moment, without downloading or writing again: first after 60 s
  (`RETRY_FIRST`), then after twice as long each time, up to every 10 min. That error is kept apart from a check's
  error, so page updates go on applying meanwhile. A failed check keeps an update that was waiting, automatic or
  pressed, since the commit the last check saw is still known. A press of the button while a check runs is answered
  at once and served when the check ends, on what it found; when nothing is left to apply (nothing newer, or the
  check's automatic update applied it), the press does nothing (`test_updates.py::NeverStops`).
- Every update is measured (#401, U23 of the plan in #330). `cache/update/history.jsonl` gets one JSON line per event,
  each with its time (`at`) and `event`: `applied` (kind none, page or worker; from and to commit; trigger `auto_web`,
  `boot`, `quiet`, `press`, `press_boundary` or `press_silence`; whether it restarts; seconds it took), `deferred`
  (music began before the write) and `failed`; for a restart `exit` (the old worker exits), `helper` (written by the
  helper: whether the new worker answered, seconds it took), `restart_failed` and `restart_retry`; and from every
  worker `serving` (the commit it loaded) and `first_sound` (when a page first said its music sounds, stamped then).
  `GET /api/update` adds `loaded_sha`, `history` (the last 5 lines) and `last_restart` (the last update that
  restarted, with its exit, helper, serving and first-sound times, `down` from exit to serving, and its retries).
  The file moves to `history.jsonl.old` past 256 KB, and only its last 32 KB are read. Every write is best effort: a
  history that cannot be written never stops an update or its restart (`test_updates.py::History`,
  `test_update_helper.py`). A rollback and the keys' deaf window join the lines with the steps that add them.

---

## 14. Data, privacy, guests

### 14.1 Folders

`cache/` (SQLite `music.sqlite`, temporary audio, Drive cache, models, `volume.log` with the volume owner's
decisions, which holds track ids), `auth/` (tokens, opt-in files), `state/`
(settings, keys, accounts, Drive config, update settings), `library/` (completed listens), `browser/` (Firefox
sign-in profile, Chrome player profile). All are git-ignored. `dev/INBOX.md` is private feedback.

### 14.2 Scopes (data_scopes.py, M37/M38)

- Every table has a scope: catalogue, private (listener) or machine-local; the test finds every `create table` in the
  sources and fails on a table without one. `report`, `export-private OUT.json`, `forget-private --yes` (writes a
  full backup first; the Drive audio index stays), and a depersonalised catalogue copy (`test_data_scopes.py`).
- `dev/fork_check.py` recognises private files and blocks a fork that would track them (`test_fork_check.py`).

### 14.3 Guest mode (`?guest`, guest_catalog.py)

- A local audition catalogue of downloaded provider tracks without any listener profile, tables or source URLs.
  Drive-archived recordings reach the guest without disk paths. Activation is memory-only and same-origin. No
  history, likes, platform feedback or volume flow (`test_guest_catalog.py`; `test_player.cjs` guest cases).

### 14.4 Resources (resource_usage.py)

- CPU of the player's own process trees as a share of all logical cores, its one-minute peak, and the sum of working
  sets. Reused pids do not inherit CPU; vanished processes do not stop sampling (`test_resource_usage.py`).
- The trees are the worker's, the player window's (by its browser profile) and the exe's: the exe names its pid and
  the folder of its WebView2 profiles on its `/api/accounts` poll, so the exe and its window count also when the
  worker runs from another folder; a pid that Windows later gives to another program does not (#253).

---

## 15. Development tooling (not player behaviour)

- `project_board.py`: GitHub Projects board CLI (list, add, note, move, adopt, link-pr) with strict identity,
  idempotency and read-only bindings; a public repository is only read (`test_project_board.py`). Cloud agents use
  `wip:` labels and draft PRs instead (AGENTS.md).
- `experiments/`: lab and variants archive; `dev/check_*.py`: optional Playwright acceptance checks with silent
  synthetic audio; `dev/*_trial.py`: local model trials.
- `recover_history.py`, `RECOVERY.json`, `provenance/`: how the source was recovered in November 2026
  (`test_recovery.py::all_python_sources_parse`).
- CI: `tests.yml` (unit tests and `node tests/page/test_player.cjs`), `agent-rules.yml`, `windows-exe.yml` (build, smoke test,
  release).

---

## 16. Test map

| Area | Tests |
|------|-------|
| Page, gestures, layout, the page's volume side | `test_player.cjs`, `test_live_ui.py`, `test_app_window.py`, `tests/visual/` |
| Queue | `test_play_queue.py`, `test_queue_fairness.py`, `test_unheard.py`, `test_stats_refresh.py` |
| Learning | `test_dislike_decay.py`, `test_misskip.py`, `test_bet_forecast.py`, `test_intro.py`, `test_session_mood.py`, `test_section_audio.py`, `test_many_ids.py`, `test_audio_features.py` |
| Feedback | `test_feedback.py`, `test_sc.py`, `test_platform_scope.py` |
| Sources, catalogue | `test_feeds.py`, `test_source_choose.py`, `test_source_worker.py`, `test_source_graph.py`, `test_catalog.py`, `test_recording_identity.py`, `test_public_youtube.py`, `test_tiktok.py`, `test_recommendation_archive.py`, `test_route_gateway.py`, `test_preparation.py` |
| Audio | `test_local_audio.py`, `test_drive_audio.py`, `test_drive_disk_cache.py`, `test_audio_staging.py`, `test_audio_ranges.py` |
| Volume, keys, desktop | `tests/volume/` (`test_flow.py`, `test_flow_invariants.py`, `test_mutations.py`, `test_owner.py`, `test_owner_endpoint.py`, `test_keys_contract.py`, `test_one_writer.py`), `test_volume_routes.py`, `test_volume.py`, `test_windows_volume.py`, `test_keys.py`, `test_desktop.py`, `test_worker_keys.py`, `test_windows_exe.py`, `test_updates.py` |
| Data, accounts, guests | `test_data_scopes.py`, `test_fork_check.py`, `test_accounts.py`, `test_guest_catalog.py`, `test_resource_usage.py` |
| Recovery and filters | `test_recovery.py` |
| Tooling | `test_project_board.py` |

---

## 17. Open gaps and contradictions

Each needs a decision or a doc fix before or during a rewrite. None was changed in this PR.

1. **Queue order vs H1.** Waiting entries are re-sorted by stake (alternating high/low, bounded wait). Nothing is
   dropped, but shown tracks can change places. The owner's rule says only the tail changes. Decide: freeze the
   shown order, or accept reordering of unchanged membership. (`play_queue.read_snapshot`, `reprice`)
2. **Low-trust mode vs H1.** With trust ≤ 50 the next track is picked from the reserve at the moment of the switch;
   the README says a shown ready track keeps its place "while it stays available". Decide whether the shown
   up-next must always play.
3. **Stale key docs.** README "Сохранённое поведение" and "Как сменить горячие клавиши" describe Alt+X / Alt+C /
   Alt+V and AutoHotkey; the code uses left/right Ctrl, two keys and Raw Input (PR #51 rewrites the README).
4. *(fixed in the public snapshot: `keys.py` wording of the volume key)*
5. *(fixed in the public snapshot: exe README on its own worker and self-update)*
6. *(fixed: README and section 7.1 describe the platform scope of M66, #196)*
7. *(fixed in #193: the hidden tag buttons and note box are gone from the page)*
8. **Dead player-backend code.** The page still carries comments and leftovers of the Spotify SDK, SoundCloud
   widget and YouTube IFrame backends (tests assert their scripts are not loaded); only local audio plays.
9. **M60 volume boost** above Windows 100 % (#25) and **M64 scale design** (#24) are open.
10. **Explicit task context.** The owner wants music fitted to the current task and mood, but declined explicit
    task input; selection has only the current track, last skip and volume raises (#32, #8 plan the rework).
11. **Style model not in the exe.** Text-embedding style scoring needs sentence-transformers, which the exe does not
    bundle; behaviour silently differs between a checkout and the exe.
12. **Key process stability.** A recurring report that the key process disappears several times a day has no known
    cause; the worker restarts it.
13. **README sections are a diary.** Several dated sections ("24.11.2026", "Компактное окно", "640×560 window") describe
    superseded states. A rewrite should take this spec, not the dated README sections, as the reference.
14. *(fixed in #285: a volume raise likes the track that sounds, the skipped one while it plays on (2.1, #100), never
    the next one that has not started, #319; the page's own volume flow and its second writer of the Windows volume
    are gone, ADR-0009)*
15. **The update boundary while a skipped track plays on.** `updates.track_boundary()` runs on every `early`, `alt_x`
    and `end` event (`player.py`). Since issue #100 a skipped track goes on sounding after its `early` event, so a
    worker update applied there can restart the worker while that track plays. `auto_core` no longer applies there
    (#368, 13); a press of the button while music plays still waits for that boundary (H9, #325). Calling the boundary
    when the skipped track stops, or the page's reported pauses (#330), would close it (#318).
