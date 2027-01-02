# The live self-test

The tests on GitHub runners drive the page with a stand-in worker and synthetic tracks, and find little of what the
listener runs into. The owner asked on 2027-01-02 (#565) for a self-test of the real player on their PC:

1. **While the owner listens, the watcher follows the player.** It reads the live player's own logs and the Windows
   peak meter of its sound. It never touches the player: it calls no route that changes anything, presses no key and
   writes nothing into the player's folder. This part is here.
2. **While the owner does not listen, a robot drives a copy of the player** for hours: skips, holds, seeks and the
   volume key, with the same measures. It drives a copy because robot skips on the live player would teach the
   recommendations and reach the streaming services. The copy needs its own folder and port, with no learning and no
   reports to services (#617). The robot comes after that change.

## What the watcher measures

The player already measures most of what a listener notices and writes it to its logs (`start_timing.py`,
dev/SPEC.md 2.1). `events.py` turns those lines into events, and `rules.py` says what counts as a finding:

| Finding | From | Limit |
|---|---|---|
| `stall` | `player: stall` | a playing track stood still over 150 ms (once is a finding) |
| `no-start` | `player: stalled, its audio did not start` | any |
| `heard-silence` | the Windows peak meter of the player's audio session, while `GET /api/volume/state` says the page sounds | silent for 5 s or more, and the sound came back while the page still said it sounded (a track that ends in silence and a pause do not count) |
| `skip-silence` | `player: start` after a skip | silence over 500 ms |
| `louder` | `cache/volume.log` | gain above 0 dB (once is a finding) |
| `slow-key` | `player: key` | press to page over 250 ms |
| `end-silence` | `player: start` after a track's end | silence over 1.5 s |
| `keys-unanswered`, `keys-refused`, `keys-slow` | `cache/keys.log` | no answer, an error, or an answer after 1 s |
| `late-worker-key` | `player: key`, `did=twin` | the worker held a press over 1 s |
| `skip-frames` | `player: frames` after a skip | a frame over 100 ms |
| `slow-next`, `slow-event` | `server: slow` | `/api/next` over 5 s, `/api/event` over 2 s |
| `database` | `worker error: database`, deferred `OperationalError` | any |
| `late-video`, `failed-video` | `player: video` | playing over 5 s after its frame, or failed |
| `exception-...` | new tracebacks in `cache/worker.err` | any, except a client that hung up (a symptom of a slow answer) |

A finding marked "once" counts at its first time; any other when it happened three times within 24 hours. Never raise
a limit to keep a finding quiet: fix the player, or ask the owner.

## Nothing personal in the findings

Findings go to public issues (AGENTS.md section 8). An event's `text`, the only thing an issue quotes, is built from
the fields `events.py` knows, never copied from the line: no titles, artists, video ids, queries or user paths. A
traceback keeps its exception type and the place in the player's code, never its message. Lines it does not know are
never quoted.

## Running it on the PC

From a checkout of this repository, with the tools Python (it has pycaw for the meter):

    python -B -m tests.soak.watch                 # follows the player, prints what it would file
    python -B -m tests.soak.watch --once          # reads the last 24 h once and stops
    python -B -m tests.soak.watch --file-issues --bot <workspace>/tools/github-bot/github_bot.py

The player folder is `%USERPROFILE%\Desktop\player` unless `--player` or `ADHD_PLAYER_DIR` names another. Every five
minutes it writes `cache/soak/summary.txt` (the medians, 95th percentiles and worst values of the last day, and the
findings), `report.json` and `events.jsonl` in the checkout's git-ignored `cache/soak/`.

With `--file-issues` a new finding opens an issue through the workspace bot, three a pass at most, most audible
first. It looks at GitHub (without a token, which allows 60 requests an hour) only when there are findings, and at
most every 30 minutes. The soak-findings workflow labels an issue that the bot opened with the hidden line
`<!-- soak-finding: <key> -->` as `soak-finding` and `agent-ready`, so the task loop takes it to a pull request. A
finding with an open issue gets a comment there when it happened again and a day has passed since it was last told;
an issue closed as not planned or a duplicate keeps it quiet; one closed as fixed gets a new issue naming it only when
the finding happened again after the issue closed, as often as its rule needs.

## Tests

`test_soak.py` runs offline everywhere: the parsing, that no id, title or path reaches an issue, the rules, the
meter's silences, the issue plan, the tail of a log that is replaced, and the workflow's guard.
