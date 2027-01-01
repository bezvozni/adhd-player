# ADR-0009: One owner of the Windows volume

- **Status:** Accepted; amended by [ADR-0013](0013-the-player-never-moves-the-windows-volume.md) (no return to 50%)
  and by [#443](https://github.com/bezvozni/adhd-player/issues/443) (the volume key only adds: the keys send no hold
  and never set Windows, so the fallback below is gone; the owner still answers a hold from older keys)
- **Date:** 2026-12-30
- **Decided by:** the owner decided on 2026-12-30 to build the volume module first, as the single owner of the
  Windows volume ([#280](https://github.com/bezvozni/adhd-player/issues/280)); the design is the agent's, in the
  pull request of [#282](https://github.com/bezvozni/adhd-player/issues/282)

## Context

What the listener hears is the Windows master volume plus the player's own gain. The owner's rules for it are
dev/volume-flow.md: every automatic change is inaudible and the player is never louder than the listener's level
(2026-12-04), the listener sets that level with the Windows volume, the gain drains slowly, Windows returns to 50%.

The owner has asked five times for the volume to work. Each round patched one place, and the next break came from
another (the last round: #275, #277 and #278, draft PR #276), because nobody owns the Windows volume:

- `keys.py` writes it: it presses Volume Up and Volume Down on every tap to show the Windows flyout, and lowers the
  volume itself while the key is held.
- Every open page writes it through `POST /api/volume`, and guesses which changes were its own with a flag and a
  one-second poll beside a long poll.
- The gain and the listener's level live in each page's browser storage and in the page handover.

The volume audit of 2026-12-29 (30 confirmed findings) traced every break to that: a tap's flyout taken for the
listener's hand, a step that overwrote the listener's change, two pages moving Windows at once, a drain that ran in
silence, a run that started louder than the last, and tests that let 11 of 18 deliberate rule breaks pass. On the
owner's install the level had sunk from -8.51 to -21.4 dB and the key had stopped raising. Six independent reviews of
the first module design then found 13 blockers, which the design this ADR records takes in.

## Decision

- The worker's volume module (`volume/`) alone writes the Windows volume, and it tags its own changes, so a change it
  did not make is the listener's. It sets Windows by compare-and-set: a set computed from a reading the listener has
  overtaken does not happen.
- The volume rules live in one place, `volume/flow.py`: a pure state machine with no I/O, no clock and no threads,
  driven by the owner thread's inputs. Each rule (R1-R10 in its docstring) has a pinned test, and a mutation gate
  checks that breaking any one of them fails a test.
- The page only applies the gain it is given to every prepared file, reports whether music sounds (with the track and
  position, and the gain it actually plays), and draws the scale.
- The keys only send commands (`/api/cmd` volup, voldown, volcancel).
- The page's localStorage key `adhd-player.volume-flow` stays the one store of the gain, the levels, the raises and
  the drain time. It is never renamed: an older page reads it, and the owner re-reads it from the page's report each
  time it starts leading. The worker keeps no volume state file.
- Forbidden: any other writer of the Windows volume (the page, `keys.py`, a route that sets it for someone else), and
  a second copy of the rules in the page or the keys.

The switch ([#285](https://github.com/bezvozni/adhd-player/issues/285), step 4 of #280) wires the module in: the
owner thread (`volume/owner.py`) is the only caller of the Windows setters while the worker runs, and the page no
longer runs rules or sets Windows. It also carries out an older page's `POST /api/volume` while it follows that page.
The keys of [#286](https://github.com/bezvozni/adhd-player/issues/286) come with the switch: they send `volup`,
`voldown` and `volcancel` and press no Windows Volume key. `keys.py` lowers Windows itself only for a hold that no owner
takes: an older worker, no worker, or an owner whose Endpoint failed to build, which answers that hold without
`"volume": "owner"`. The single-writer check below allows `keys.py` for that fallback alone. This ADR is Accepted with
the switch, which carries the keys, so the two reach `main` together.

## Alternatives

- **The rules in the page, as a JavaScript module.** The page cannot be the single writer: several pages can be open,
  a page swaps itself in place on an update and the live host reruns the old code when the new one fails, so two
  generations or two windows move Windows at once (#180). The page only sees Windows through polls, so it has to
  guess which changes were its own, and the audit of 2026-12-29 found it guessing wrong.
- **The keys process as the owner.** `keys.py` has no HTTP server, restarts whenever its code changes, and cannot know
  whether music sounds or which page leads.
- **A volume state file in the worker.** It goes stale while an old page leads, and publishing it as the gain makes
  the music louder at lead entry (three reviews found this as a blocker). The gain the playing page actually applies
  is the truth, so the owner takes it from the page's report instead, and the page's store stays the only copy.
- **The browser's per-application volume (ISimpleAudioVolume) as the gain.** It would let the worker order gain and
  Windows itself, but a Chrome window shares one session among all its tabs, the Windows mixer shows and changes it,
  Windows remembers it per program and the player's WebView2 process may be shared with other WebView2 programs, and
  an old page next to a new one would lower the sound twice.

## Consequences

- **Pros:** one writer, so the own-or-foreign guesswork and the two-writer races are gone; every rule is one function
  with an exact test that runs offline in milliseconds; a broken rule fails a test (the mutation gate), not the
  listener's evening.
- **Costs:** a change to the rules is worker Python, so it reaches the live player only with a worker restart, not by
  the page's in-place swap. The page and the worker need a small protocol (a state long poll, a page report, the
  acknowledgement by the gain the page plays); a return step up waits for the page, and a page that does not answer
  in 2 s makes the module rest for 30 s. The switch changes the worker, the page and the keys at once and merges as
  one burst. The check that nothing else writes the Windows volume arrives with the switch (#285).

## Verification

- `tests/volume/test_flow.py` — an exact example for every rule and edge case of `volume/flow.py`: the drain, the
  settle and the like threshold, the level, the silence clamp, the first look, a level per device, the return with the
  page's acknowledgement, the key tap, the hold, compare-and-set results (an 'unknown' read-back included), lead entry
  in either order and from old and broken stores, and the flyout regressions of draft PR #276.
- `tests/volume/test_flow_invariants.py` — an independent suite written from the flow's contract alone: seeded random
  walks against fake endpoints (two tapers, six grids, compare-and-set) and a page that plays each gain late or never,
  checking after every event that the music is never louder than what the listener already heard or their level,
  that the level moves only through gestures the listener made (never at the read-back of the flow's own set), and
  that Windows moves only while the music is audible.
- `tests/volume/test_mutations.py` — more than 75 single-rule mutations of `volume/flow.py`, each of which must fail
  an assertion in one of the two suites above, while the unmutated module passes them all.
- `tests/volume/test_owner.py` — the owner thread against a fake Endpoint: actions in the flow's order with one set
  per input, the read-back after an unknown set, the device id after every reacquire, lead and follow by the active
  page's report, the key commands (a tap answered with what it really raised), the likes, the first lead entry after a
  restart and the owner's log.
- `tests/volume/test_one_writer.py` — nothing but the owner and the fallbacks for when no owner runs names a Windows
  volume setter, and the page never posts a Windows volume, waits on it itself or keeps a copy of the rules.
- `tests/volume/test_keys_contract.py` — the real key logic against the owner's real answers: a hold lowers Windows
  through the owner alone, the keys lower it themselves only when the answer lacks `"volume": "owner"`, and every
  answer to a tap has its label.
- `tests/desktop/test_volume_routes.py` — the worker's routes: the state long poll and the page report, the volume
  commands, no request thread touching the system volume, and the old routes setting nothing while the owner leads.
