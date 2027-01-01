# ADR-0013: The player never moves the Windows volume by itself

- **Status:** Accepted
- **Date:** 2026-12-31
- **Decided by:** the owner chose the simple scheme on 2026-12-31: the Windows volume is the listener's maximum, the
  volume goes up only with the hotkey and down with the Windows volume
  ([#442](https://github.com/bezvozni/adhd-player/issues/442)). Amends ADR-0009 in one point: the return to 50% goes.

## Context

What the listener hears is the Windows volume plus the player's own gain (ADR-0009). Until this decision the player
brought Windows back to 50% by itself (R4 of `volume/flow.py`, `WINDOWS_HOME`): 0.5 dB every 2 s, each step made up by
the gain so that nothing was heard, with waits for the page to play the gain, rests, a learned step of the sound card
and the read-back of every step.

Nobody could hear the return, and nobody could follow it either: the owner asked for one clear description of how the
volume works and found that the return made it impossible to keep in mind. It was also the largest part of the
volume rules and of their reviews' findings. A Windows move cannot be made inaudible by itself: the sound card steps
by 0.5 dB on the owner's PC and 1% of the slider near 50% is about 0.29 dB, while the drain's step is 0.04 dB, so every
Windows step needed the gain to cancel it at the right moment.

## Decision

- The player never moves the Windows volume by itself. `volume/flow.py` makes a Windows set only for a tap whose raise
  needs Windows (the gain is at 0 dB, or the music is at the level, R5) and for a held key's step (R6, the listener's
  own lowering, until #443 takes the hold out). No tick, reading, report, lead entry, follow, device change or set
  result ever asks for one.
- The player's gain stays at or under 0 dB, so the Windows volume is the most the player can play. The gain still
  drains unheard (R2), the clamps still only lower it (R7), and a tap raises it (R5).
- Lowering is the listener's, with the Windows volume. A new rule that wants Windows somewhere is a new decision, not
  a change to R4.

## Alternatives

- **Keep the return to 50%.** Windows near the middle leaves room both ways for the gain and for the hand. Rejected:
  it was the part nobody could follow, it needed the most code and tests, and the room it kept is not needed when the
  key raises Windows itself at the level (#354).
- **A boost above Windows 100% by the gain** (#25). Open as an idea, not planned: it would make the player louder than
  the listener's Windows volume, which this decision keeps as the maximum.

## Consequences

- **Pros:** the rules fit in a paragraph (dev/volume-flow.md); a Windows change is always the listener's or their
  key's; R4's waits, rests, learned steps, make-up and their tests are gone; the owner's slider stays where they put it.
- **Costs:** Windows may sit anywhere, so a tap at the level raises Windows sooner (where Windows is low) and a hand
  raise may have little room (where it is high). Some code for the flow's own set that went through unseen stays,
  though only a tap uses it now; ten mutants of it went from the gate because no input tells them apart any more
  (`tests/volume/test_mutations.py`); #464 simplifies that code. The 50% marks on the scales mean nothing until #461 takes them out.

## Verification

- `tests/volume/test_flow_invariants.py` — the walks fail on any SetWindows that is not a tap's at key_up and any
  SetWindowsPct that is not a held key's step; `test_windows_never_moves_by_itself` plays a minute far from 50% and
  expects no set.
- `tests/volume/test_mutations.py` — two mutants that move Windows by themselves (a drain step on Windows, a tick that
  raises Windows like a tap) must fail a test.
- `tests/volume/test_owner.py` — the owner thread makes no Windows set while it waits for a new page
  (`test_the_wait_for_the_hello_makes_no_automatic_windows_set`) or after it leads again.
- `tests/exe/test_volume_e2e_live.py` — cases f1 and f2 on the Windows runner: Windows at 80% and at 25% does not
  move while the music plays, and only the drain is heard.
