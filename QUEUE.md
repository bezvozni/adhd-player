# Music That Works idea queue

## Now

No task is active. M16 is prepared locally and awaits the first player publication in the dedicated the private board chat. Keep new wishes here until that chat activates repository issues.

## Developer with ADHD

The user can send as many ideas as they want, in any order. The agent records them, works on one at a time, and keeps a return point for unfinished work. See the [operating rules](AGENTS.md). The mode can evolve as the user describes what helps.

## Open items

| ID | User's intended result | Checkpoint and next step |
|---|---|---|
| M01 | Music keeps playing through natural transitions and manual skips, even when ranking or the network is slow. | The regular tab completed 181/181 seconds and automatically played MTVSN. Manual skips also changed tracks. A later “Play music” report has no recorded cause. At inspection one tab was playing “The Script” with the button hidden. The current page shows the button for a rejected play request or when yielding to another tab. Check the reason on recurrence and measure the SQLite delay during a transition. [Browser decision](history/music.md#d-111) |
| M02 | Follow today's mood. Two or three skips can mean a different direction, even for the same listener on the same day. | Drafts cover audible milliseconds, a short-term model, and local choices from the reserve. Test two changes of direction in one session. Separate immediate rejection, hesitation, buffering, seeking, and an undone skip. Whether the new direction fits requires a listening session. |
| M03 | Let a guest listen without signing in and adapt from locally available tracks. The owner's connected services can supply material during development. | A guest catalog and page exist in the working tree. Verify a clean guest session with external internet offline. Check playback, adaptation, and isolation from the owner's listening history, likes, and platform feedback. |
| M04 | Identify strong beats, musical changes, choruses, meaningful lyric lines, and passages people replay. | Opening signatures and acoustic changes already exist in SQLite. Section detectors and metadata handling are partly written. For each available marker, check the timestamp and its evidence. Identify gaps in timed lyrics and replay data for real tracks. |
| M05 | Sometimes give the same song another chance at a strong moment when the listener hesitates. | Depends on M02 and M04. Integration was interrupted. Verify a single well-timed jump, an immediate ordinary skip afterward, the existing double-press gesture, and whether the listener stays after the suggested moment. |
| M06 | Quickly rebind global shortcuts, including a single Esc or multiple modifiers. Offer detailed settings for the setup gesture, sound, and timeout. | The Windows handler was installed and tested on an isolated desktop. The corresponding implementation still needs its own checkpoint. Physical input in the user's foreground application has not been verified. [Shortcut decision](history/music.md#d-108) |
| M07 | Show exact remaining Jev and Codex allowance alongside usage. | Codex limits and Jev usage have been measured. Exact Jev balance last required an authenticated TypeSafe Billing source. When available, compare the player's number with that account's balance. [Integration history](history/music.md#d-106) |
| M08 | Once the player consistently delivers the right music, release a fork others can run, connect to their services, customize, and contribute back to. | The user decides when the music is satisfactory. Release conditions, including the requested fork and pull request workflow, are in the [player README](README.md). A clean-install test is pending. |
| M09 | Build an initial catalog from what YouTube Music and Spotify make available without personal accounts. | Separate from offline playback in M03. Test the sources available to a clean install, distinguish app credentials from personal sign-in, and measure whether those sources can seed the first listening session. |
| M10 | Check earlier requests that remain relevant after later corrections. | Reconcile the conversation, [decisions](history/music.md), code, and observed behavior. Cover sources and platform feedback, local audio, queue and bet rules, contact, layout, and resource use. Give uncovered gaps their own IDs. |
| M11 | A contributor can describe a wish in ordinary language and continue development with a small coding model. | A fresh small model handled the hour-format wish, passed the offline browser checks and drafted a PR in an isolated fork. [Trial and scope](history/music.md#d-112). Next, try a change spanning two components, interrupt it halfway and check whether a fresh agent can finish it from the fork. Track any technical instructions the contributor has to supply. |
| M13 | A new contributor can distinguish a regression from a machine-specific test failure. | A clean source export at `cae2598` passed 57 browser checks. With an empty local cache and this machine's Python packages, 150/152 Python tests passed. The TikTok test failed on a missing `dislike.CHROME` import and the watchdog test expected the owner's AutoHotkey installation. Both are resolved by the desktop adapter (`desktop/`): Chrome comes from `desktop.chrome_path()` and the AutoHotkey executable check runs only on Windows. On Linux 206/207 Python tests pass with one Windows-only skip. Repeat the clean-copy check on Windows. |
| M15 | Learn whether each pre-play bet predicted the listener's reaction. | The source now freezes accepted bets and adjusts future forecasts on a confirmed outcome. Six focused tests passed. Check the new path after the worker's next controlled deployment. |
| M16 | The agent manages player development in the existing private board project. People can edit readable cards by hand and filter by repository. | The [board](history/music.md#d-113) exists and the [16 initial cards](dev/project-board-seed.json) are ready locally. First publication belongs to the dedicated the private board chat. Once the real repository exists, follow the [handoff](README.md#first-publication-in-o-fiverr), confirm the Repository filter and record the result. |

Next unused ID is **M17**. The interrupted work is preserved in the working tree. M01 through M05 have no combined end-to-end acceptance. The private feedback file `dev/INBOX.md` supplies additional observations. Give actionable requests from it an ID here.

## Closing an item

Record the ID, result and verification in [project history](history/music.md) in the parent workspace, or in the commit and PR in a standalone fork. Then remove the completed row. For a cancellation or replacement, record the reason and successor when applicable. Never reuse an ID.
