# Handoff: where the work stands and how to continue

**State on 2026-12-29, main at `09078ea`.** This page is for a coding agent that has only this repository and its
GitHub issues and pull requests. It has no chat history and no private notes. Until 2026-12-29 the working notes
lived in chat sessions, and the owner is archiving those sessions. Everything an agent needs to continue should
be here or in the files and issues this page links to. Issue #257 added this page.

AGENTS.md stays the binding rulebook, and this page does not repeat it. It adds what AGENTS.md, README.md,
[tests/README.md](../tests/README.md) and the ADRs leave out: the current state, the order of open work, the
questions that wait for the owner, and the practices and pitfalls learned so far. "The owner" means the GitHub account
`bezvozni`, which owns the repository and listens to the player.

## Refresh this page before you rely on it

The numbers below are a snapshot. Re-read GitHub before acting on them. These are read-only GET requests on a
public repository. A cloud session runs them with `gh api`. On the owner's PC, AGENTS.md keeps agents off the
owner's personal `gh` login, so send the same paths to `https://api.github.com/` without a token, for example
`curl -s 'https://api.github.com/repos/bezvozni/adhd-player/pulls?state=open'`, or read them through the bot.

```
git fetch origin main && git log --oneline 09078ea..origin/main        # what merged since this page
gh api 'repos/bezvozni/adhd-player/pulls?state=open' --jq '.[] | [.number,.draft,.head.ref,.title] | @tsv'
gh api --paginate 'repos/bezvozni/adhd-player/issues?state=open&per_page=100' \
  --jq '.[] | select(.pull_request|not) | [.number,([.labels[].name]|join(",")),.title] | @tsv'
gh api 'repos/bezvozni/adhd-player/commits/main/check-runs?per_page=50' \
  --jq '.check_runs[] | [.name,.conclusion] | @tsv'
gh api 'repos/bezvozni/adhd-player/actions/runs?branch=main&per_page=20' \
  --jq '.workflow_runs[] | [.name,.event,.head_sha[:7],.conclusion] | @tsv'
gh api 'repos/bezvozni/adhd-player/actions/workflows/visual.yml/runs?event=schedule&per_page=3' \
  --jq '.workflow_runs[] | [.head_sha[:7],.conclusion,.created_at] | @tsv'     # same for exe-live.yml
gh api repos/bezvozni/adhd-player/releases/latest --jq .tag_name        # the exe the players update to
```

When you change the state described here, update this page in the same PR, or open a docs PR right after.

## 1. Start here

Read in this order:

1. [AGENTS.md](../AGENTS.md). Its carousel block (`carousel-core-rules v2026-12-09b`) is binding. CI enforces parts of
   it (section 2 below). Check for a newer block in `main` the way the block describes.
2. This page.
3. [README.md](../README.md): what the player is, the code layout, how to run it.
4. [tests/README.md](../tests/README.md), then [tests/visual/README.md](../tests/visual/README.md) and
   [tests/exe/README.md](../tests/exe/README.md).
5. [dev/SPEC.md](../dev/SPEC.md): the behaviour reference, rules H1-H9 in section 0, open contradictions in section 17.
   Some of its lines are out of date (section 8 below).
6. [docs/adr/README.md](adr/README.md): the decisions that tests enforce.
7. The README of the area you work in (section 8).

AGENTS.md links `PROJECT-CONTEXT.md` and `HISTORY.md`, and dev/SPEC.md mentions `dev/INBOX.md`. None of the three is in
this repository (section 10).

## 2. How changes reach GitHub and the live player

### Who writes to GitHub, and how

- **Cloud sessions** push branches, open draft PRs, set labels, mark PRs ready and squash-merge through the Claude
  GitHub App. On GitHub this work shows the owner's login `bezvozni` as author and merger, not a bot. #144 and every
  later PR came this way. A PR body written in a cloud session starts with a `<!-- claude-projects-attribution ... -->`
  comment, whoever pushed it: many of the PC bot's PRs carry it too, for example #70, #115, #139 and #142. So the
  comment does not tell you who opened a PR; the PR's `user.login` does.
- **PC agents** write only through the workspace bot `<workspace>/tools/github-bot/github_bot.py`, as AGENTS.md says.
  Its author app opened #1-#32 and most PRs #33-#142. The bot is not in this repository, and nobody has checked its
  usage since 2026-12-15. Run it with `--help` before relying on these last known forms: `push <owner/repo> --dir
  <checkout> --branch <b>`, `pr <owner/repo> --head <b> --base main --title "..." --body-file <md> --session withheld`,
  and `issue <owner/repo> --file <md>`, where the first line of the file is the title. The bot could not delete a
  branch, close a PR or set an assignee. The last time it merged, it needed three things: the owner had marked the PR
  ready, Actions were green, and the reviewer app approved from a session other than the author's.
- **Cloud limits.** A cloud session cannot read or write the owner's private Project board, because GraphQL is
  refused. It works with issues, labels and PRs over REST, as "Working without project_board.py" in AGENTS.md
  describes. It cannot download Actions artifacts, because the proxy refuses the blob host, so read the job logs
  instead (section 6). Tag pushes were refused too, last checked in mid-December.

### A change from issue to merge, as practised

AGENTS.md has the rules. This is how the 2026-12-29 audit PRs followed them (for example #234 and #256):

1. Take an issue: the issue exists, no open draft PR or `wip:*` label covers the same files, and the label
   `wip:claude/<issue>` is on it. The label matches the branch `claude/<issue>-<words>` and comes off after the merge.
2. Open the PR as a draft right away and list the files you plan to change. If you could not open it early, say so in
   `## Отклонения`, as the audit PRs did: their worker sessions could not push.
3. The body has, in this order: `Closes #<issue>`, `Правила: carousel-core-rules v2026-12-09b`, then `## What the
   listener wanted`, `## What changed` and `## How to check it`. The last holds the commands with the expected and
   observed results, then a `Still for a listener:` line and a `Left for the owner:` line. After those come `## Review`,
   `## Who did what` and `## Отклонения`.
   [.github/PULL_REQUEST_TEMPLATE.md](../.github/PULL_REQUEST_TEMPLATE.md) has only the three listener sections, so
   add the rest yourself.
4. The `Who did what` table has the columns `Step | Who | Harness | Model | Effort | Session`, with one row each for
   writing, review, any fix or merge from main, the re-review and the merge. Session is written `withheld`.
5. Commit trailers: `Harness: ...`, `Model: ...`, `Effort: ...` and `Session: withheld`. Give the reason in
   `## Отклонения` (the repository's privacy rule keeps agent session ids off GitHub); reviewers flag a missing note
   as a nit. Drop any `Claude-Session:` trailer a harness adds, because the Privacy check fails on its link. Likewise
   remove any agent-session link a harness appends to a PR body or comment, which the Privacy check never reads; a
   plain "Generated with Claude Code" line is enough. Author and committer emails must be noreply addresses.
6. A separate, fresh session reviews. If your harness can start a subagent with no context, use one. Otherwise give
   the owner a ready review prompt to paste into a new session: the PR link, what to check and what to return. GitHub
   review approvals are not used, because the author and the reviewer both appear as `bezvozni`. The verdict goes
   into `## Review`: `First review: ...`, then `Second review: ...` after fixes, and `Nits left as they are:`. When you
   merge `main` into a branch to resolve a conflict, a fresh reviewer compares the resolution with both parents,
   reruns every suite and notes it in the body.
7. Squash-merge with an explicit message: the PR title plus `(#<PR>)` as the title, and `Closes #<issue>` as the body
   (on `main`, 09078ea is "... (#234)" with the body "Closes #197"). Nothing else from the branch commits reaches
   `main`. AGENTS.md wants the labels on every agent commit, so end the squash body with the merging agent's own
   `Harness:`, `Model:`, `Effort:` and `Session: withheld` lines (the merge API takes `commit_message`). The squash
   commits on `main` up to 09078ea carry none; if you cannot set the message, say so in `## Отклонения`.

### What the CI rule checks reject (`.github/scripts/check_agent_rules.py`)

- The branch must match `<agent>/<issue>-<word>-<word>...`, with at least two words after the issue number:
  `claude/12-fix` fails, `claude/12-fix-timeout-2` passes.
- `Closes #n` must name the same issue number as the branch.
- The version line must not be older than the marker in AGENTS.md.
- A `## Отклонения` section turns only branch-name and draft failures into warnings. It never excuses a missing
  `Closes` or version line. The draft check runs only on the `opened` event.
- The Privacy check (`.github/workflows/privacy.yml`) reads commits and added lines only. It never reads PR bodies,
  issues or comments, and editing a body does not rerun it, so check those yourself.

### Who may merge

- AGENTS.md says a PR merges only after the owner's explicit yes, with no auto-merge.
- Since 2026-12-15 the owner has allowed cloud sessions to open draft PRs and to merge their own PRs once they are
  reviewed and green. This approval is written only in the PR bodies, for example the `## Отклонения` and the Merged
  row of #234, not in AGENTS.md. The owner also approved merging the whole audit batch on 2026-12-29; that answer was
  given in a chat that is now archived, so this page is its record.
- Those chat sessions are now archived. Ask the owner whether the standing approval still holds before you rely on it.
  Always ask before a merge that changes the exe shell or the worker in a big way (next part).
- `main` has no branch protection, no rulesets and no auto-merge. GitHub enforces neither review nor green CI, so the
  merging agent checks both itself.

### Merging to `main` deploys to the owner's live player

- How the live player is installed. `updates.py` knows two kinds of folder: a git checkout that fast-forwards to
  `main`, and the folder the exe unpacked (`player\` beside `ADHDPlayer.exe`, no `.git`), which downloads commits
  with a read-only token. As last known (2026-12-08, from notes that are now archived), the owner's live player is
  the exe with its data in that `player\` folder, and the Task Scheduler task `ADHD Player` that
  `desktop/windows/install-startup.ps1` registers was disabled. Confirm this with the owner (section 5). Never touch
  that folder, that task, or the `<repo>.run/` copies AGENTS.md describes.
- The live player checks `main` every 10 minutes and updates itself ([updates.py](../updates.py), `EVERY`,
  `DEFAULTS`). `auto_web` is on by default. It applies at once every commit that needs no worker restart
  (`needs_restart()`): `player.html`, `ui/`, docs, `dev/`, tests and `.github`. The open page swaps itself in place, so
  even a docs-only merge lands in the live player's folder.
- `auto_core` (worker Python, then a worker restart between tracks) and `auto_exe` are off by default. The owner's own
  settings live on their PC, and the repository cannot see them.
- A push to `main` that changes anything under `desktop/windows/exe/` or `.github/workflows/windows-exe.yml`, even a
  comment or the README there, publishes a release `exe-<12 hex of the commit>` marked latest. Every running exe with
  `auto_exe` on swaps itself to it between tracks.
  - Example: #233 edited comments in `desktop/windows/exe/`, and its merge burst published `exe-09078ea1c043`, which
    is now the latest release.
  - Hand-made `exe-v*` tag releases use `--latest=false`, and the exe ignores them. No such tag has been pushed yet.
  - Details are in [desktop/windows/exe/README.md](../desktop/windows/exe/README.md) and the "Publish the exe for
    self-update" step of [windows-exe.yml](../.github/workflows/windows-exe.yml).
- So merge only green, reviewed PRs, and merge them in bursts so the player updates rarely. In a burst most Visual and
  Windows exe runs on `main` show "cancelled". That is expected: `visual.yml` cancels in progress, and `windows-exe.yml`
  keeps one waiting run per group. Look at the run of the last commit.
- Never restart, stop or reconfigure the live player, and never use its data (AGENTS.md, "Continuing in another coding
  agent").

## 3. Where the work stands

### Repository history

- This repository was recreated on 2026-12-09 from one snapshot commit (`36c65e4`), so that it starts from a clean
  history, and the older private repository was deleted. It has been public since about 2026-12-13.
- Issues #1-#32 were carried over on 2026-12-09. Titles with an M-number come from the old repository, and the first
  PR here is #33.
- **Issue and PR numbers in older text point to the deleted repository.** They collide with unrelated items here: for
  example, the hot-reload card linked old #83, and #233 corrected it to #29. Many M-numbers cited in code and docs
  (M01, M03, M33, M50, M54 and others) have no issue here. For those, the code comment, dev/SPEC.md and
  [docs/notes-2026.md](notes-2026.md) are the reference. M64 is used twice, by #11 and #24.
- Every ported change merged on 2026-12-13 as PRs #33-#45, which closed #1-#13. Nothing from the old repository is
  waiting to be ported.

### The code audit of 2026-12-29

- Six area auditors and three independent verifiers audited `main` at `e3a92bc`. The audit session reported 74
  findings, of which 73 were confirmed. The raw report is not in the repository. The issues labelled `code-audit`
  carry the findings, and some findings confirmed existing issues, such as those indexed in #110.
- **Wave 1** was #145-#170 plus #107: bugs and broken tests. **Wave 2** was #185-#202: performance, dead code and docs.
  Each fix had its own branch, one implementer, a fresh reviewer, and a fix and re-review when needed.
- All 45 fix PRs are merged: #203-#246 and #256. #256 went first, at 13:21 UTC, and 39 more followed by 13:29. Five
  had clashed with sibling PRs. They were merged with `main`, re-reviewed and merged at 13:48 UTC: #205 (closes #148),
  #215 (#159), #231 (#188), #233 (#196) and #234 (#197). Check that those five show as merged; they should.
- The bigger items the audit did not fix are #171-#184, either waiting for the owner or blocked. The reviews' follow-ups
  are #247-#255.

### Checks and releases on 2026-12-29

- `main` at `09078ea` is green. In a Linux checkout of it, the Python suite ran 785 tests, all OK with 45 skips
  (Windows only, or Mono for 11 of them; section 6). The `.github/scripts` suite ran 9 tests, all OK, and the page
  contracts passed. Visual and Windows exe passed on CI. The last push run of the live exe tests, on `23e0970`,
  passed.
- The last scheduled Visual and Exe runs were green, but both ran before the audit merges. Check the first scheduled
  runs on post-audit `main` (refresh commands above).
- Latest release: `exe-09078ea1c043`, about 1.3 MB.
- Open PRs: none. Open issues: 70, including #257, which the PR that adds this page closes. Remote branches: only
  `main`, because merged branches are deleted.
- No open issue carries `agent-ready`, `visual-finding` or `exe-finding`, so the task loop (section 7) has nothing to
  take.
- `wip:` labels: #66, and #257 until this page merges. The #66 label is a stale taken mark from 2026-12-14, with no
  branch or PR (section 4).

## 4. Open work, in a suggested order

Check every item against current `main` first: the audit merges touched many of these code paths.

**A. Audit follow-ups #247-#255: small and well specified, mostly no owner decision needed.**

1. **#247 is urgent.** Search seeds in `sources/search_tracks.py` and `sources/user_playlists.py` write out the years.
   From 2027-01-01 they search for last year's music. Build the years from the current year and pin it with a
   fixed-date test.
2. #248: `/api/event` with no kind raises. Answer 400 and cap Content-Length.
3. #249: `_safe_path` still raises in two places.
4. #251: privacy check edge cases.
5. #252: rotate `worker.log`.
6. #254: the pool re-check can stall.
7. #255: five small leftovers. AGENTS.md wants one issue per change, and the CI check ties `Closes #n` to the
   branch's issue number, so five PRs that each close #255 would close it at the first merge. Open one issue per
   bullet, link each from #255, and close each with its own PR. Close #255 when the last one merges (a second
   `Closes #255` line in that PR does it). The index bullet repeats an owner question from #220 (section 5).
8. #250: key hand-over after sleep and after a window closes. Its second half assumes a yes to the owner question
   left in #208 (section 5).
9. #253: tray usage. This needs an exe release, so it reaches the live player (section 2).

**B. The 2026-12-14 silence defects, indexed in #110.** The player went silent and its window would not reopen. #110
lists the defects by priority: group 1 (worker locks: #82, #83, #85, #86, #87, #89, #90, #91), group 2 (the page should
carry on: #94, #99, #100, #98, #97, #103, #96, #102, #101, #104) and group 3 (exe and update: #108, #109).

- Work group 1 from the top, then the first five of group 2, then group 3.
- #85 has its fix written in the issue: commit inside the same lock block.
- #82 needs the owner first (section 5).
- #110 still shows #107 as unticked. #107 was closed by #256, so tick it.

**C. Bigger audit items #171-#184.**

- Waiting for the owner: #171, #172, #174, #175, and #180 and #181, which wait for the #104 volume rule.
- Waiting for #66: #173 and #182, both in `drive_audio.py`.
- Need an exe release and the live exe tests: #176, token-free updates, which has the highest impact.
- Test work:
  - #179: test the acquisition and upload paths before removing the copied ffprobe helpers.
  - #178 with #138: the hot-update safety paths, and a walk step "page replaced in place". #138's blockers, #79 and
    #92, are closed.
  - #177: merge the two findings scripts.
- #183: pin `LABSN/sound-ci-helpers@v1` in `exe-live.yml` to a commit SHA.
- #184: the pool re-sort. Do it after the #82 decision.
- A sensible order once unblocked: #183, #176, #179, #178 with #138, #177, #184.
- If the seeds source in #171 is ever revived, fix it first: `sources/seeds.py` writes an origin string that
  `music.taste_sets` does not read, so its reference tracks would be dropped without a word.

**D. Board and agent docs.**

- #81: the `wip:` label format, where the board binding lives (`cache/project-board.json`, git-ignored, so a new
  worktree lacks it), and leftovers about the Agent field.
- #84: the board helper sends only queries for a public repository.
- Neither is blocked.

**E. The older backlog #14-#32: the owner's idea cards from the old repository.**

- None is scheduled. On 2026-12-06 the owner asked that the recommendation idea cards stay open. That was said in a
  chat that is now archived and is not on any issue, so this page is its record. Do not close them without the owner.
- Some issue bodies are out of date:
  - #14: its open steps #5-#7 are done (PRs #37-#39). The tests moved (#53) and the page was split into blocks
    (#58, #60, #62).
  - #29: the C# WebView2 exe is the chosen wrapper (desktop/windows/exe/README.md).
  - #26: a bounded disk cache now exists in `cache/drive-audio/` (dev/SPEC.md section 8.2).
  - Ask the owner before closing #29 or rewriting the others.

**Not touched on purpose:** #112 and #113, design questions about the docked playlist (section 5), and #66 until the
owner answers.

## 5. Waiting for the owner

Each of these waits for the owner's answer. The Blocks column says which open work waits on it. "Nothing open" means
the work it is about is merged: the answer decides whether a follow-up issue is needed, and nothing else waits. Read
the linked issue or PR first. Many merged audit PRs end their body with a `Left for the owner:` line.

| Question | Blocks | Read |
|---|---|---|
| Does the 2026-12-15 standing approval to merge reviewed green PRs still hold now that the chat sessions are archived? | every merge by an agent | section 2, #234 `## Отклонения` |
| Is the live player still the exe from 2026-12-08, with the scheduled task disabled, and which update switches are on? | knowing what a merge reaches | section 2 |
| The committed play queue is never filled: retire it, with the about 40 test call sites that drive it, or give it a production writer? | #82's fast path, #184 | #82 and its audit comment |
| A Windows volume change while nothing sounds: is it the listener's level? | #180, #181 | #104, [dev/volume-flow.md](../dev/volume-flow.md) |
| The fix edits the `live-host` script, which reloads every open page once on deploy. Go ahead? | #102 | #102 |
| Should a window that started a track before its first poll keep the keys, and should closing a window hand the keys straight to the last-seen open window? | #250 (its second half assumes yes) | #208 `Left for the owner:` 1-2 |
| Docked playlist: the current title is cut off, and the status line and clock hide as the card shrinks | #112, #113 | #112, #113 |
| Drive library layout, folder rename, any move of the owner's Drive files, the stale `wip:claude/66` label, and unpublished work for it that exists only outside the repo | #66, #173, #182 | #66 |
| Allow anonymous update reads on the public repository, with an optional token? | #176 | #176 |
| Revive or delete six unscheduled YouTube source modules | #171 | #171 |
| Wire in or remove the strong-moments writers. The proposal has two open questions | #172 | #172, #20, [docs/strong-moments.md](strong-moments.md) |
| Feed audio features from the archive path, or drop them | #174 | #174 |
| Delete or fix the Electron prototype | #175 | #175 |
| Drop the possibly unused `recommendation_audio_order` index? | #255's index bullet | #220, #255 |
| Bring back liked-track fingerprinting while `music.AUDIO` is off, or drop the taste tables | nothing open | #233, #196 |
| Keep the API-only DISLIKE path? | nothing open | #207 |
| Data scopes of `drive_audio`, `emb` and `audio_features` under forget-private and export-catalog | nothing open | #245 |
| Guest mode reading genres from the account library sync | nothing open | #242 |
| Backfill audible onsets for recordings archived before #162 | nothing open | #239 |
| Spotify year range by UTC or local midnight | nothing open | #203 |
| Exe rollback, the one-at-a-time release group, and keeping the `exe-v*` trigger | nothing open | #256, #107 |
| Bare "Mix" titles; re-linking public YouTube Music pool tracks; `KEYS_CHECK_S`; the unknown-release-type wait | nothing open | #215, #213, #222, #243 |
| The `choose()` formula; the bench's `source_only` model versus the live picker | nothing open | #226, #217 |
| The panel's guard while a page swaps; the cross-site load of `/`; the experiment card wording | nothing open | #235, #237, #212 |
| Queue contradictions: waiting entries re-sorted by stake, and a reserve pick at the switch | nothing filed; a queue rewrite | dev/SPEC.md section 17, gaps 1-2 |
| Is the Google OAuth app published to production, and has the player re-consented? | unattended Drive access beyond seven days | #26, [dev/recommendation-archive.md](../dev/recommendation-archive.md) "Limits and next checks" |
| Does the scheduled task loop keep running? | new `agent-ready` findings turning into draft PRs by themselves | section 7 |

## 6. Checks

### In a fresh Linux container

CI uses Python 3.11, the version the exe ships.

```
python3.11 -m venv ~/venv-adhd
grep -v '^sentence-transformers' requirements.txt > ~/req-ci.txt   # torch is gigabytes; no test imports it
~/venv-adhd/bin/pip install -r ~/req-ci.txt
~/venv-adhd/bin/python -B -m unittest discover -s tests -t . -p "test_*.py"     # 785 OK, 45 skipped on 2026-12-29
~/venv-adhd/bin/python -B -m unittest discover -s .github/scripts -p "test_*.py"
node tests/page/test_player.cjs          # Node 22; prints "Browser contracts passed, ..."
python .github/scripts/check_adr.py
python .github/scripts/check_privacy.py origin/main HEAD    # sees only committed lines
cd tests/visual && npm ci && npx playwright test             # about 3 min on 4 cores
```

The Carousel core rules check reads the PR event. To try a branch name and PR body before you open the PR, write a
minimal event and run it:

```
cat > /tmp/event.json <<'EOF'
{"action": "opened",
 "pull_request": {"head": {"ref": "claude/247-current-year-seeds"}, "draft": true,
                  "body": "Closes #247\nПравила: carousel-core-rules v2026-12-09b"}}
EOF
python .github/scripts/check_agent_rules.py /tmp/event.json AGENTS.md    # prints "Carousel core rules: OK"
```

- **Run the Python suite inside a git checkout.** Several tests call `git ls-files`. In a plain `git archive` export,
  11 of them fail. After `git init && git add -A && git commit` the export passes.
- **The 45 skips on Linux:**
  - 18 exe live tests, which run only on CI Windows.
  - 16 that need the Windows `csc.exe`.
  - 11 in `tests/desktop/test_exe_unpack.py`, which need `csc.exe`, or `mcs` and `mono` on PATH. Mono is not
    preinstalled in the cloud container.
  - `windows-exe.yml` runs all 27 C# tests on Windows.
- **Visual tests:** `@playwright/test` is pinned to 1.63.0. If the container already ships the matching Chromium (see
  `PLAYWRIGHT_BROWSERS_PATH`), skip `npx playwright install`. Bumping the pin breaks that match.
- **Piping test output:** use `set -o pipefail`. Without it a failing node test passes an `&&` chain, and that once
  broke `main`.
- **Probing one page behaviour:** copy `tests/page/test_player.cjs` and replace the first
  `await testQueueHttpFailurePreservesReadyPlayback();` with your probe, using `gestureHarness()`. The copy needs
  `player.html` and `ui/` two levels up. In the fake harness `setInterval` is a no-op and the fake Audio fires
  `playing` inside `play()`. Since #154 a test that never settles fails with "did not finish" instead of passing in
  silence.

### What each CI workflow guards

| Check name on a PR | Workflow | Runs on |
|---|---|---|
| Python unittests, Player page contracts (node) | `tests.yml` | every PR, push to `main` |
| States, part 1-4 of 4, Report, Findings | `visual.yml` | every PR, push, every 3 h (GitHub runs it less often), manual |
| ADR verification links | `adr.yml` | every PR, push |
| No personal data | `privacy.yml` | PR opened, reopened, synchronize |
| Carousel core rules | `agent-rules.yml` | PR events, `edited` included |
| build | `windows-exe.yml` | PRs touching the player (path filter), push to `main`, `exe-v*` tags, manual |
| The exe on Windows, Findings | `exe-live.yml` | PRs and pushes touching `desktop/**`, `server.py`, `page_bus.py`, `volume_events.py`, `worker.py`, `tests/exe/**`, `.github/workflows/exe-live.yml`; 4 times a day; manual with a `tests` input |
| (records baselines) | `visual-baselines.yml` | the `visual:update` label, same-repo branches only |

What a cloud container cannot do: build the exe, run the Windows C# tests, or run the exe live tests. Push a draft PR
and read the results. To read a failed job, run `gh api repos/bezvozni/adhd-player/actions/runs/<run_id>/jobs`, then
`gh api repos/bezvozni/adhd-player/actions/jobs/<job_id>/logs`. The exe workflows print full errors and log tails into
the job log for this reason.

### Other pitfalls

- [CONTRIBUTING.md](../CONTRIBUTING.md) tells outside contributors to use `git switch -c my-change`. That branch name
  fails the Carousel core rules check, and so does a PR without the `Closes` and version lines. The owner's agents push
  branches to `bezvozni/adhd-player` itself, not to forks: for them, "the contributor's fork" in AGENTS.md ("From a
  wish to a pull request") is this repository. The `visual:update` workflow works only for branches in this
  repository.
- ADR numbers 0001-0003 and 0005-0007 exist. 0004 was reserved by another open change (PR #115 says so without naming
  it), believed to be the unpublished #66 work (section 10). The next new ADR is 0008.
- A module that `music.py` imports at load time must not `import music`. `music.py` runs as `__main__`, so the import
  would create a second copy. That is why `voice_audio.py` has its own `HERE`.
- When PRs are stacked and the lower one is squash-merged, merge `main` into the next branch before squashing it. In
  add/add conflicts keep the branch side (`git merge -X ours origin/main`); the now archived notes record that #50 and
  #51 were merged this way on 2026-12-13.
- A run that hits the 30-minute job limit while a step with a 4-minute timeout (`timeout-minutes: 4`) never times out
  is a lost GitHub runner, not the code. Re-run it. This happened once on #205, in the Window check step, which
  normally finishes in under a minute.

## 7. Continuous testing and the issue loop

- **Visual** ([tests/visual/README.md](../tests/visual/README.md), ADR-0006). Scheduled runs take 40 new random walks
  per window, seeded by the run. When a scheduled or `main` run fails, `tests/visual/support/findings.mjs` opens an
  issue labelled `visual-finding` and `agent-ready`, at most 5 per run. It comments "Seen again." on every failed run,
  with no quiet period. A failing claim can be marked `known: { '<claim>': <issue> }` in `states.spec.mjs`. None are
  marked now.
- **Exe live** ([tests/exe/README.md](../tests/exe/README.md), ADR-0007). These tests run only on a CI Windows runner
  (`@live.ONLY_ON_CI`). On the owner's PC they would skip, pause or quieten the music. `tests/exe/run.py` retries a
  failed test twice. `tests/exe/findings.py` opens issues labelled `exe-finding` and `agent-ready`, and comments at
  most once a day unless the error changed. #177 tracks how the two scripts' rules diverged.
- **The task loop** is an agent run that takes open `agent-ready` issues and turns each into a draft PR. It never
  merges. Its labels are `agent-loop`, `agent-reviewed` and `agent-changes`, described in the repository's label list.
  - Its code and run instructions are not in this repository. `tests/exe/findings.py` names them as
    `github-workflow/LOOP.md` in `bezvozni/agentic-carousel` (section 10). If you cannot find or read it, ask the owner.
  - The loop runs from a schedule that the owner set up outside this repository. Whether it keeps running is the
    owner's call.
  - A loop review can only be a COMMENT review, because the author and the reviewer are both `bezvozni`. The verdict
    goes into labels and the `Who did what` table, as in #144.
  - When a finding does not reproduce on current `main`, comment on the issue and remove `agent-ready`. Otherwise the
    loop takes it again on every run. This was done for #132 and #133.
  - The loop's last build was #144, the fix for #143.

## 8. Area map

Read the files listed for an area before you change it. The standing rules are the ones that tests or the owner hold to.

- **Process and page.**
  - Read: [dev/SPEC.md](../dev/SPEC.md) sections 1 and 12, `server.py`, `player.py`, `player.html`, `page_bus.py`.
  - One worker serves 127.0.0.1:8791. `cache/worker.lock` keeps it single-instance. Only the newest active page
    receives key commands.
- **UI blocks and live editing.**
  - Read: [ui/README.md](../ui/README.md), [dev/vite/README.md](../dev/vite/README.md).
  - Do not edit the `<script id="live-host">` at the top of `player.html`. Any change to it reloads every open page
    once on deploy and interrupts the music (#102).
  - The owner's UI rules are in dev/SPEC.md H6 and sections 11.1-11.5: no scrolling anywhere, no CSS gradients or
    box-shadows (`tests/page/test_player.cjs` enforces this), and no in-page volume slider. Agree animations with the
    owner first.
- **Volume.**
  - Read: [dev/volume-flow.md](../dev/volume-flow.md) and the volume-flow block in `player.html`.
  - Every automatic change is inaudible, and the player is never louder than the listener's level (2026-12-04).
  - Windows returns to `WINDOWS_HOME` = 50%, a constant with no setting.
  - Open: #104, #24 and #25.
- **Keys.**
  - Read: `desktop/windows/hotkeys/keys.py`, the README table, dev/SPEC.md section 10.
  - Raw Input, listen only: left Ctrl for volume, right Ctrl to skip. Notes that bind keys to Alt+X/Alt+C, F6/F7 or
    AutoHotkey are obsolete. The name "Alt+X" lives on for the right-Ctrl skip and undo gesture (`altxGesture` and
    `commitAltx` in `player.html`, dev/SPEC.md section 2.3).
- **Exe, runtime and updates.**
  - Read: [desktop/windows/exe/README.md](../desktop/windows/exe/README.md), `updates.py`, ADR-0002, ADR-0003 and
    ADR-0005.
  - The shell is C# 5 only, built by the Windows `csc.exe`.
  - CI fails an exe over 5 MB. Packages change through `desktop/windows/exe/runtime-requirements.txt` plus
    `python desktop/windows/exe/build.py --lock`, which rewrites `desktop/windows/runtime-lock.json`.
  - The updaters still require a GitHub token on the public repository (#176). Some comments still say "private repo".
  - Exes from before the small-exe change refuse a self-update under 10 MB and reach it through a bridge release,
    or by a hand replacement once (exe README, "Python", #68).
- **Drive audio and the archive.**
  - Read: `drive_audio.py`, [dev/recommendation-archive.md](../dev/recommendation-archive.md),
    [dev/drive-connection.md](../dev/drive-connection.md), ADR-0003.
  - A Drive failure makes a track unavailable and never plays a substitute (H2).
  - `drive_audio` refuses a file whose parent is not the configured folder. #66 must change that before any
    reorganisation.
  - The audio archive keeps downloading while the page is open (AGENTS.md, 2026-12-02). Audio comes only through a
    separate local route service that is not part of this repository; do not restart, reconfigure or import it
    (dev/recommendation-archive.md, `route_gateway.py`).
  - The Drive sign-in uses the player's own Desktop OAuth client, saved at `state/drive/oauth-client.json` on the
    owner's PC. A Google External app left in Testing issues refresh tokens that expire after seven days. Never publish
    or reconfigure that Google app yourself: dev/recommendation-archive.md ("Limits and next checks") says not to publish it
    automatically, and publication is the owner's call (section 5). The player re-consents through
    `drive_audio.py connect` or its own sign-in (the tray menu, the red row in the page); see
    [dev/drive-connection.md](../dev/drive-connection.md).
  - [dev/drive-pilot.md](../dev/drive-pilot.md) and
    [dev/recommendation-preparation.md](../dev/recommendation-preparation.md) are dated history from Nov 29-30. The
    rclone reader in drive-pilot.md is superseded by ADR-0003.
- **Data.**
  - Read: `data_scopes.py`, dev/SPEC.md section 14.
  - Every new table needs a scope, or `tests/core/test_data_scopes.py` fails.
  - The live database runs in WAL mode. Read a copy with `file:<path>?immutable=1`, as
    `experiments/2026-12-recommendations/bench/export_dataset.py` does. Never test against it.
- **Selection and recommendations.**
  - Read: `player.py` `selection_mode()`, `retention.py` `pick_by_source`, `play_queue.py`,
    [experiments/2026-12-recommendations/README.md](../experiments/2026-12-recommendations/README.md),
    `selection/bench.py`.
  - Live selection is `source_only` (#40, #41). `MUSIC_SELECTION_MODE=full` brings back the other signals, which are
    kept in code. Change this only on the owner's decision.
  - H1: a track shown in the queue will play. Replacing queued tracks is #23, far future, and needs the owner's
    decision.
  - Never use "this track has audio" as a feature. Audio is kept mostly for tracks listened through, so the feature
    leaks the answer (experiments card).
  - Do not redo the model trials in [dev/local-model-trials.md](../dev/local-model-trials.md).
  - ML models cannot be downloaded in the cloud, so audio models run on the owner's PC.
  - Audio features are never fed in Drive-primary mode (#174), and liked tracks are not fingerprinted (`music.AUDIO =
    False`, #196).
  - The panel's wished-for backend fields have no issue yet: mode per track, reasons for exploration picks, the
    candidate funnel and per-source proof. Read `ui/algo-panel.js` and `player.py` `_collect_stats`.
- **Platforms.**
  - Read: `platform_scope.py`, the README "Sources" paragraph. `tests/repo/test_docs_match_code.py` keeps those two in
    step.
  - A Spotify track plays only through an exact, verified twin recording (dev/SPEC.md section 8.1).
- **Experiments.**
  - Read: [experiments/README.md](../experiments/README.md), [experiments/lab/README.md](../experiments/lab/README.md).
  - One experiment is one branch and PR. Keep rejected variants, use synthetic data only, and keep media over 1 MB out
    of git.
  - The index table is generated by `experiments/lab/index.py`; do not edit it by hand.
  - Hot-reload videos and variant sources are in the owner's private archive, not here.

**Known stale docs, apart from the audit fixes:**

- dev/SPEC.md section 6 still calls #40, #41 and #43 open PRs, and section 11.6 calls the panel draft PR #42. All
  merged on 2026-12-13; the panel is `ui/algo-panel.js`.
- dev/SPEC.md cites README sections that moved to [docs/notes-2026.md](notes-2026.md) when the README was rewritten
  in #51.
- #14 "Boundaries" asks agents to avoid the selection files. That boundary ended when #40-#45 merged.

## 9. Standing decisions, with dates

| Date | Decision | Where |
|---|---|---|
| 2026-12-02 | Develop in isolated copies with synthetic data; the audio archive never stops while the player is open | AGENTS.md, dev/recommendation-archive.md |
| 2026-12-04 | One branch and one PR per change. Automatic volume changes are inaudible and never louder than the listener's level | AGENTS.md, dev/volume-flow.md |
| 2026-12-05 | One exe that unpacks once beside itself | desktop/windows/exe/README.md |
| 2026-12-06 | Keep the recommendation idea cards open. Measure real audio first and judge variants on the offline bench before they touch `retention.py` | section 4 E (the first part was said only in the archived chat), experiments/2026-12-recommendations/README.md |
| 2026-12-07 | Windows only, with no Mac or Linux builds. The update token is read-only and kept locally | README.md, updates.py |
| 2026-12-08 | Nothing personal on GitHub. Every non-page control lives in the tray menu. AutoHotkey dropped. YouTube Music, Spotify and SoundCloud on by default (M66). No big-bang rewrite: spec first, then module by module. The current-track card drops its lines as the track plays, by design | AGENTS.md, desktop/windows/exe/README.md ("The tray menu"), `platform_scope.py`, #14, `tests/visual/support/truth.mjs` (`KEPT_UNTIL`) |
| 2026-12-09 | The repository was recreated clean. Claude sessions own the recommendation and selection code again; the old boundary in #14 is obsolete | section 3, #40-#45, #213, #231 |
| 2026-12-13 | The repository is public, so Actions minutes are free; older notes about exhausted minutes are obsolete. Web plus Vite for live editing, after the hot-reload experiment. Source-only selection (M69) | experiments/2026-12-hot-reload/README.md, #56, [dev/vite/README.md](../dev/vite/README.md), #40 |
| 2026-12-14/15 | The exe carries no ffmpeg, rclone or Python | ADR-0002, ADR-0003, ADR-0005 |
| 2026-12-15 | Cloud sessions may open draft PRs and merge their own reviewed, green PRs. Confirm it still holds (section 2) | #234 `## Отклонения` |
| 2026-12-29 | The owner approved merging the whole audit batch, PRs #203-#246 and #256, in a chat that is now archived; this page is its record | section 3 |

## 10. What is not in this repository

- **The owner's PC workspace** (`<workspace>`) may hold:
  - private instructions in `<project>/private/adhd-player.AGENTS.md`, as AGENTS.md describes;
  - the parent workspace's `PROJECT-CONTEXT.md` and `HISTORY.md`, which AGENTS.md links;
  - `dev/INBOX.md`, which dev/SPEC.md section 14 calls private feedback;
  - the GitHub bot.
  A cloud agent cannot see any of these. This page and the repository are enough to continue without them. If one of
  them disagrees with this page, ask the owner.
- **`bezvozni/agentic-carousel`**, the shared agent rules. AGENTS.md and this page point there for
  `protocols/CORE_RULES.md` (the source of the carousel block), `protocols/DEVELOPER_COLLABORATION.md`,
  `github-workflow/worktrees.py` and `github-workflow/LOOP.md` (the task loop). A cloud session may have no access to
  that repository: on 2026-12-29 a cloud session's reads of it were refused, because the session had not been given
  access. You can act without it: the carousel block
  in AGENTS.md is the binding copy, and AGENTS.md sums up the collaboration rule (one change per branch and PR, one
  change at a time per agent). If you need one of those files, ask the owner for access or for its content.
- **The old private repository's history** (issues, comments, unmerged branches) and the experiment media are in the
  owner's private archive. Ask the owner if you need something from it.
- **Unpublished work for #66** (a Drive library module and an ADR) was written on 2026-12-14 and never pushed. Redo it,
  or ask the owner for it.
- **The live player's data and accounts** (`auth/`, `browser/`, `cache/`, `state/`, `library/`, runtime folders) are
  never in git (`.gitignore`, `dev/fork_check.py`). Neither are the owner's update settings, tokens or listening
  history.
- **Chat history.** Do not assume access to any earlier chat or agent session. If a decision you need is not in this
  page, an issue, a PR or a doc, ask the owner and record the answer on the issue.
