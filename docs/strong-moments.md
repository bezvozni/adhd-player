# Strong moments in a track (M04): approach before implementation

Status: proposal for the listener to accept or change. Nothing here changes the player yet.

The card asks to **describe the approach before broad implementation**, and the November 30 priority says:
learn from the **actual sound**, mainly the **opening the listener hears before deciding to skip**. Titles,
genres and other metadata stay for identity, search and display, not as a taste signal.

## What already exists (GitHub `main`, 2026-11-26)

| Kind | Where | Evidence class | What it is |
|---|---|---|---|
| `beat_accent` | `section_audio.py` | acoustic | three or more regular attacks after a rise in level |
| `repeated_section` | `section_audio.py` | acoustic | a passage whose sound returns later in the recording |
| opening signature + `intro_moment` | `intro.py` | acoustic | feature vector of the first seconds and prominent points inside them |
| `marked_chorus` | `highlights.py` | uploader | a chapter titled chorus / refrain / припев |
| `replay_peak` | `highlights.py` | population | YouTube "most replayed" heat ≥ 0.8 |
| `lyric_candidate` | `highlights.py` | lyrics | timed lyric lines from an LRC file |
| `section_listen` | `highlights.py` | this listener | how long a later passage was heard when offered |

Stored in `track_section(audio_key, ms, kind, strength)` and `intro_*` tables. All offsets are tied to the
audio file (`audio_key`), not to a title, so two uploads of one song do not share moments by accident.

## The gap

1. Each kind has its own strength scale; nothing says **which evidence class** a moment rests on, so an
   acoustic guess and a real replay peak look alike to the selector.
2. There is no listener evidence for the **opening** itself beyond skip time. M54 (misskip) and M55 (motif
   change) in #59 / #62 add the first pieces; M17 (#66) adds a volume burst at the exact position.
3. Nothing has been checked against known timestamps of real tracks.

## Proposal

**Step 1 — one evidence record per moment.** Keep the existing tables; add an `evidence` column
(`acoustic | uploader | population | lyrics | listener`) and keep `strength` comparable only within one class.
The selector may combine classes, but the record never mixes them.

**Step 2 — the opening first.** For every candidate, the first 15 s get: audible onset (M54), opening
signature, and the first acoustic moment. Listener evidence attaches to this window: skip before audible onset
= no evidence (misskip), skip right after a motif change = contrast cue (M55), stay past 20 s = positive,
volume burst = strong positive at that position (M17).

**Step 3 — verify on real timestamps.** Pick 10 tracks the listener knows well, write down by ear where the
drop / chorus / first hook is, and compare with `beat_accent`, `repeated_section`, `replay_peak`. Accept a kind
only if it lands within ±2 s on most of them. A small script prints the table; no model is trained on it.

**Step 4 — use it (M05).** Only after step 3: when the listener hesitates, offer a jump to the strongest
**verified** later moment, at most once per track, without counting the jump as listened time.

## What not to do now

- No lyric meaning or genre labels as a taste signal (Nov 30 priority).
- No new heavy model; the opening signature already exists.
- No population replay data as "what this listener likes"; it is a prior for *where* to look, not *whether*.

## Questions for the listener

1. Is ±2 s the right tolerance when you mark a drop by ear?
2. Should a volume burst (M17) count as the strongest positive signal, above staying to the end?
