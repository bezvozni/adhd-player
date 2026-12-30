# Volume flow: hidden feedback

## Goal

A "hidden game": the player's own gain falls slowly and unheard; the listener raises the Windows volume by hand, which
is a positive engagement signal (a like). The player then brings Windows back to 50% and makes up every step with its
gain, so what is heard stays the same. This manufactures explicit positive feedback for selection.

## The owner's rules

- heard = Windows dB + the player's gain dB.
- Every automatic volume change is inaudible, with a large margin: small, slow steps (2026-12-04).
- The player is never louder than the listener's level (2026-12-04).
- The listener sets the level with the Windows volume, and only while the player's music sounds (2026-12-29, #104).
  A raise never lowers the level; a lowering by hand sets a lower level (2026-12-30, #104).
- A tap of the volume key adds a third of what is left up to the level and never sets it (2026-12-08).
- Holding the volume key lowers Windows; the hold starts after 500 ms (2026-12-30, #286).
- Windows returns to 50% (`WINDOWS_HOME`) unheard (2026-12-08).
- No volume slider in the window; the scale only shows (dev/SPEC.md H6, #266).

## Who does what (ADR-0009, #285)

| Part | Its job |
|---|---|
| `volume/flow.py` | Every rule, pure: no I/O, no clock, no threads. The rules are R1-R10 in its docstring; each has a pinned test in `tests/volume/test_flow.py`, and `tests/volume/test_mutations.py` checks that breaking any one fails a test. A new volume rule goes here and nowhere else. |
| `volume/owner.py` | One thread in the worker, started before the HTTP server: the only reader and writer of the Windows volume while the worker runs. It feeds the flow (Windows' change events, a sanity read every 5 s, the page's reports, the key commands, a tick every 250 ms) and carries out what the flow asks with the `Endpoint` of `desktop/windows/volume.py`, built on this thread. |
| `player.html` | Applies the gain it is given to every prepared file, reports what sounds, writes the store while it is led, and draws the scale. It keeps no copy of the rules (`tests/volume/test_one_writer.py`). |
| `keys.py` | Sends `volup` for a tap. Until #286 it still shows the Windows flyout with a volume-up and a volume-down press after a tap and lowers Windows itself during a hold. |

## Lead and follow

The owner leads the page that `page_bus` counts as active (the one that gets the key commands) once that page's latest
report says protocol 2, it is not leaving, and its generation has not been replaced. Otherwise the owner follows:

- An older page (from before #285) runs its own flow. Its `GET`, `POST /api/volume` and `/api/volume-wait` go through
  the owner thread, and a tap goes to that page.
- A protocol-2 page that is not led keeps the gain it plays and does not write the store.

While it leads, `POST /api/volume` sets nothing and `POST /api/volume-event` is dropped: a like comes only from the
flow (`volume_events.py` records it with its source and dBs).

## The page and the owner (protocol 2)

- **The state.** The page holds `GET /api/volume/state?token=<token>`. An empty, stale or other-boot token answers at
  once; the current token waits up to 10 s for the next change. The answer carries, at the top level: `token`, `lead`,
  `leadPid`, `lastLeadPid`, `gainDb`, `levelDb`, `levels`, `raiseTimes`, `lastDrainAt`, `windowsDb`, `windowsPct`,
  `muted`, `deviceId`, `sounding`, `audible`, `routed`, `gesture`, `pending`, `system`, `now`. The page plays `gainDb`
  only while `lead` is true.
- **The report.** `POST /api/volume/page` with `{pid, gen, protocol: 2, sounding, appliedGainDb, moment, store}`,
  where `moment` is `{videoId, queue_id, pos, at, playing}` of the track that sounds, or null (#319: never the next
  track that has not started). The page reports at once when what sounds or the gain it plays changes, when a new
  owner answers, and every 5 s while the music sounds. `appliedGainDb` is how the owner knows that a step down of the
  gain has been played before it raises Windows (R4).
- **The store.** `localStorage['adhd-player.volume-flow']` = `{gainDb, ceilingDb, levels, raiseTimes, lastDrainAt,
  windowsDb, deviceId}`. It is never renamed: the next run and an older page read it. The owner re-reads it from the
  page's report each time it starts leading, so a new run never starts louder; the worker keeps no volume file. Only
  the page the owner leads, or led last while it follows, writes it.
- **A swap in place** (M58). The old generation hands over the owner's state, its token, the track that sounds and
  the gain, plus the older fields an older page reads (`lastDb`, `ceilingDb`, `raiseTimes`, `lastDrainAt`), and tells
  the owner it leaves (`leaving: true`). The new generation reports under a new `gen` of the same `pid`. The flow
  settles an open gesture when the lead changes and keeps its level through the swap (R3), so a raise by hand just
  before an update is not lost (`tests/exe/test_volume_e2e_live.py` case i).
- **An older worker.** When the owner's routes answer 404 the page plays its stored gain, draws the scale from
  `GET /api/volume` (checked again every 5 s), and a tap raises the gain alone by a third toward the stored level and
  reports `POST /api/volume-event` as before. It never sets Windows and never waits on `/api/volume-wait`.
- **Guest and preview** pages play at 0 dB and report nothing.

## The scale

Along the bottom edge, 36 px, no labels (the owner: the principle must be visible and it must look like a real
scale): a ruler with a tick every 5% (longer every 10%, the 50% Windows returns to in blue) over two rounded bars on
one axis. Lower, blue = Windows 0-100%. Upper = the player's own, stretched over exactly the Windows part: dim amber =
its room, bright amber = what is heard. White pointer = the listener's level. It is drawn from the owner's state, not
draggable, and hidden while Windows is unknown.

## Parameters (volume/flow.py)

- A raise is a like from +0.5 dB (`RAISE_DB`); a lowering sets the level from 0.05 dB (`LOWER_DB`); a gesture settles
  4 s after its last change (`SETTLE_MS`).
- Drain: -0.04 dB (x0.995) a step (`DRAIN_DB`), every 10 s plus 10 s per raise in the last 10 minutes, at most every
  2 min (M44), only while the music is audible; floor -40 dB (`GAIN_FLOOR_DB`), ceiling 0 dB.
- Return: 0.5 dB every 2 s (`MOVE_STEP_DB`, `MOVE_EVERY_MS`), larger if the device ignores so small a step; nothing
  within 1 point of 50% or below 2% (silence). Down: Windows first, then the gain up by what Windows gave, as far as
  the gain's room to 0 dB allows. Up: the gain down first, Windows once the page plays it. A page that does not play a
  step in 2 s makes the return rest 30 s.
- Tap: +1/3 of what is left up to the level (linear), the gain first, Windows for the rest; nothing within 0.05 dB of
  the level (`AT_LEVEL_DB`).

## Diagnosis

`cache/volume.log` (git-ignored, on the PC only: it holds track ids): one JSON line per decision of the owner thread,
moved to `volume.log.1` at 2 MiB. Line kinds: `in` (a flow input that did something, with the state after it), `set`
(every Windows set and its outcome), `flow` (the flow's own notes: drain, step, settle, clamp), `lead` (a change of
lead, with why), `cmd` (each key command and what it did), `legacy_set` (an older page's `POST /api/volume`),
`device_event`, `reacquire`, `endpoint` and `routed` (the device and where the page's audio goes), and `like`,
`like_dropped`, `stale_cmd`, `report_dropped`, `error`.

## History

Before 2026-12-08 the gain was never applied to the audio (the page set `volume` on the backend object, not the
audio element), the key raised the system volume only up to a ceiling the system already sat at, and a raise at full
gain lost half to the system lowering. Until #285 every open page ran these rules itself and wrote the Windows volume
through `POST /api/volume`, guessing which changes were its own; the audit of 2026-12-29 traced the breaks of the
volume to that (ADR-0009).
