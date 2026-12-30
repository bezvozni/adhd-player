# Volume flow — hidden feedback (design)

## Goal

A "hidden game": the player slowly lowers the Windows system volume
(imperceptibly); the listener raises it manually, which is a positive engagement
signal. Each manual raise is partially "absorbed" into the player's own gain,
and the system volume is lowered back so the perceived level stays the same.
This manufactures explicit positive feedback for selection.

## Hard constraints (recorded 2026-12-04)

- Every automatic volume change the player makes MUST be strictly inaudible,
  with a large margin (small, slow steps).
- The player must never make it louder than the listener wants.

## Mechanism (The owner 2026-12-08; player.html "volume flow")

Heard level = Windows dB + player gain dB.

1. The player's gain always falls, far too slowly to hear and with a large
   margin, but not so slowly that it takes all day (the drain, M44).
2. With the Windows volume the listener sets the player's maximum. Once they
   are done (4 s without a change), what they hear is their own level. A raise
   is a like, one per gesture.
3. Then the player slowly, unheard, brings Windows back to 50% (from above or
   below; one constant, WINDOWS_HOME, the owner is not sure of 50), adjusting its own
   gain by exactly what each Windows step gave (0.5 dB every 2 s). Only the
   drain is heard. The gain smooths Windows' coarse 1% steps. The gain cannot
   go above 0 dB, so a level too loud for that keeps Windows higher until the
   drain makes room.
   At the very bottom (Windows below 2%) nothing moves: 0% is silence, which
   no gain can match, so bringing Windows up could make it audible.

Every step can only dip for a moment, never get louder: going down, Windows
first and then the gain; going up, the gain first, then Windows. A new move by
the listener comes first; the return resumes once they are done.

- "100% for us" is the listener's own level: what they heard when they last
  set Windows (by hand; settled after 4 s). The volume key (keys.py sends
  "volup") adds a third of what is left up to that level per tap (the Alt+C
  rule): the gain first, Windows only for what the gain cannot hold. A tap is a
  like but never sets a new level; above it is the boost (M60). Holding the key
  lowers Windows (rule 3 then applies).
- The gain is kept in localStorage, so a new run never starts louder.
- The volume scale along the bottom edge (36 px, no labels, the owner: the principle
  must be visible and it must look like a real scale): a ruler with a tick
  every 5% (longer every 10%, the 50% Windows returns to in blue) over two
  rounded bars on one axis. Lower, blue = Windows 0-100%. Upper = the player's
  own, stretched over exactly the Windows part: dim amber = its room, bright
  amber = what is heard. White pointer = the listener's own level.

## Parameters

- A hand gesture counts once, by its net change, when it settles; a net raise
  from +0.5 dB is one like, recorded at the moment the gesture began. The volume
  key's own Windows flyout (+2 points, then -2) changes nothing: a gesture that
  began within 2 s of a tap and nets under 0.5 dB either way, or within 1 point
  after the key's own points, or within 2 points if it began within 0.3 s of the
  tap. A gesture that began within 0.3 s of a tap, or within 2 s after it, ends
  once it is back where it began in points (a reading 0.5 dB or more away only
  once it has left that point), so a press by hand after a tap counts once the
  flyout's gesture has ended. When the flyout does not come back to its exact
  point (Windows' keys stepping to an even number from an odd level, not
  verified; a press the tap's own set overwrote with the gain full; the clip at
  100%; a flyout read once from a fractional level under about 15%, back in
  points but 0.5 dB or more away), its gesture stays open for 4 s and can
  swallow a press by hand until #286 removes the presses (issue #275;
  dev/SPEC.md V2). Settle 4 s; step 0.5 dB every 2 s
  (larger if the device ignores so small a step).
- Drain -0.04 dB (x0.995) a step; every 10 s, +10 s per raise in the last
  10 minutes, at most every 2 min (M44); floor -40 dB.
- Volume key: +1/3 of what is left up to the listener's own level (linear).

Before 2026-12-08 the gain was never applied to the audio (the page set
`volume` on the backend object, not the audio element), the key raised the
system volume only up to a ceiling the system already sat at, and a raise at
full gain lost half to the system lowering.
