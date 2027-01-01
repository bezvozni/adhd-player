# Volume flow: hidden feedback

This is the one description of how the player handles the volume. The rules themselves live in `volume/flow.py`
(R1-R10 in its docstring), each with a pinned test; the decisions behind them are ADR-0009 (one owner of the Windows
volume) and ADR-0013 (the player never moves the Windows volume by itself).

## Goal

A "hidden game": the player's own gain falls slowly and unheard; when the listener wants it louder, they say so with
the volume key or the Windows volume, and that raise is a positive engagement signal (a like) for selection.

The Windows volume is the listener's: it is the most the player can play, and the player never moves it by itself
(2026-12-31, #442). The player's own gain is the only thing it changes on its own, always at or under 0 dB, so the
player is never louder than Windows lets it be. Louder goes only through the volume key; quieter goes through the
Windows volume (the owner: the volume goes only up, and only with the hotkey; down is for the system slider).

Why no automatic Windows moves: until #442 the player brought Windows back to 50% in small steps and made up each
step with its gain. Nobody could hear it, but nobody could follow it either, the owner included, and it was the source
of much of the volume code and of its bugs. A Windows move cannot be inaudible by itself: on the owner's PC the sound
card steps by 0.5 dB, and 1% of the Windows slider near 50% is about 0.29 dB, while the drain's step is 0.04 dB; only
the gain moves the sound finely enough. So the player now leaves Windows where the listener put it.

## The owner's rules

- heard = Windows dB + the player's gain dB.
- Every automatic volume change is inaudible, with a large margin: small, slow steps (2026-12-04).
- The player is never louder than the listener's level (2026-12-04).
- The listener sets the level with the Windows volume, and only while the player's music sounds (2026-12-29, #104).
  A raise never lowers the level; a lowering by hand sets a lower level (2026-12-30, #104).
- A tap of the volume key adds a third of what is left up to the level and never goes past it (2026-12-08); a third
  under 1 dB goes all the way. At the level it raises the level itself, a third of what is left up to Windows 100%
  at full gain, and what it made heard is the new level (2026-12-31, #354).
- The volume key only adds (2026-12-31, #443): a press of 500 ms or longer does nothing, and the listener lowers with
  the Windows volume. Until #443 a hold from 500 ms on lowered Windows (2026-12-30, #286).
- The player never moves the Windows volume by itself (2026-12-31, #442, ADR-0013). Only the listener moves it: by
  hand, and with a tap that needs Windows for its raise (the gain is at 0 dB, or the music is at the level); the owner
  also still serves a hold from keys older than #443. Until #442 Windows returned to 50% unheard (2026-12-08).
- No volume slider in the window; the scale only shows (dev/SPEC.md H6, #266).

## Who does what (ADR-0009, #285)

| Part | Its job |
|---|---|
| `volume/flow.py` | Every rule, pure: no I/O, no clock, no threads. The rules are R1-R10 in its docstring; each has a pinned test in `tests/volume/test_flow.py`, and `tests/volume/test_mutations.py` checks that breaking any one fails a test. A new volume rule goes here and nowhere else. |
| `volume/owner.py` | One thread in the worker, started before the HTTP server: the only reader and writer of the Windows volume while the worker runs. It feeds the flow (Windows' change events, a sanity read every 5 s, the page's reports, the key commands, a tick every 250 ms) and carries out what the flow asks with the `Endpoint` of `desktop/windows/volume.py`, built on this thread. |
| `player.html` | Applies the gain it is given to every prepared file, reports what sounds, writes the store while it is led, and draws the scale. It keeps no copy of the rules (`tests/volume/test_one_writer.py`). |
| `keys.py` | Only sends `volup` for a tap; a press of 500 ms or longer sends nothing (#443). It presses no Windows Volume key and never sets the Windows volume, so Windows shows no flyout, and its corner label says what the owner answered (dev/SPEC.md section 10). Until #443 a hold sent `voldown {hold, n}` about every 90 ms and `volcancel {hold}` at its end, and lowered Windows itself when no owner took it; the owner still answers those commands for keys that were not restarted yet. |

## Lead and follow

The owner leads the page that `page_bus` counts as active (the one that gets the key commands) once that page's latest
report says protocol 2, it is not leaving, and its generation has not been replaced. Otherwise the owner follows:

- An older page (from before #285) runs its own flow. Its `GET`, `POST /api/volume` and `/api/volume-wait` go through
  the owner thread, and a tap goes to that page.
- A protocol-2 page that is not led keeps the gain it plays (while the owner leads another window, that window's
  gain), and writes the store only if it was the page led last.

While it leads, `POST /api/volume` sets nothing and `POST /api/volume-event` is dropped: a like comes only from the flow
(`volume_events.py` records it with its source and dBs, and as its `level` the Windows percent of the reading its
Windows dB is, or none when the owner no longer holds that reading, for example after a device switch settled it). An
older page's `POST /api/volume` whose request gave up (3 s) is never set later: that page has already moved its gain for
it.

`volup` on `/api/cmd` goes to the owner whenever it runs, and so do `voldown` and `volcancel`, which only keys older
than #443 send; its answers carry `"volume": "owner"`. It handles such a hold itself in both modes: a `voldown {hold, n}` answers `said: "lowering"`, or `"ended"` for a
hold it has already cancelled, ended at a tap or replaced by a newer one (it keeps the last 16 ids and compares them
for equality only, since the keys take them from the wall clock); `volcancel {hold}` ends that hold and answers
`steps`, how many of its hold sets moved Windows (also when a tap ended it first), for the keys' log line (#340); a
`volup` ends any open hold, because a tap can overtake its hold's `volcancel`. A tap goes to the flow while the owner leads,
and to the page while it follows (`said: "forward"`), except during a swap in place (below). The owner answers a tap it leads once the tap's
Windows set, that set's result and, after an unknown result, the read-back are done, with what the tap really did (the
flow's `tap_said`): `raised`, `silent`, `no_level` (no level known for this output yet), `no_room` or
`windows_unknown`. `no_room`: the music sounds but nothing the owner could see rose, because the gain is at 0 dB and
Windows could take nothing (at 100%, the system's top, or the music on another output, so further taps say the same)
or its set did not land (failed or overtaken by the listener's
hand) or was never seen to land. A set nobody saw land (its read-back failed too) may still have raised Windows by
about the part the tap asked, or by up to one rounding of the sound card more; under the level whatever that puts over
the level comes off at the next known reading's clamp (R7), and at the level the next known reading shows how far it
rose and raises the level by that. `windows_unknown`: the music sounds but the owner cannot read the Windows
volume (a failed read not yet read again, an earlier set nobody saw land, no `Endpoint`), so it raises nothing; it is
never `silent` while the page sounds and Windows was not last known muted. A failed read keeps the last mute state
known, so a tap while muted or paused says `silent`, also after an unmute whose read failed, until a reading comes. The
tap's like counts only what it saw rise, and a tap that raised nothing it could see records none. The keys' corner
label for each answer is in dev/SPEC.md section 10. With no
`Endpoint` (it failed to build; the owner tries again every 30 s) the owner cannot set Windows: it answers a new hold
without `"volume": "owner"` and `said: "no_system_volume"`, so the keys lower Windows themselves to the end of that
hold, and it serves an older page's `GET` and `POST /api/volume` with the desktop module's old functions on its own
thread (they need no callbacks, and one thread still writes).

A request thread hands its command or set to the owner thread under a lock: the owner thread claims it before it acts,
and the request gives up (`503 busy` after 2 s; an older page's set after 3 s) only on one that was not claimed. One
that was claimed is waited for until it is done, so "busy" or "not set" never answers something that happened; a tap
whose Windows set takes longer than the keys wait for an answer (`keys.py` `ANSWER_S`, 4 s) gets none there, which
says nothing either way. The keys show no label then, nor for a `busy` or any other error of the owner but `409 no
player page open`. Only an owner thread still at it 30 s after the claim (hung) answers a command `504` with
`"begun": true`, and an older page's set with "not set".

Where the page's audio plays (`routed`): the owner asks Windows whether a browser has an active audio session on the
controlled output as soon as the music sounds, then every 5 s, and 1 s after an answer that it plays elsewhere. A
device switch asks again before the next tick, and so does a tap. One answer that it plays elsewhere takes the
Windows part out of every tap at once, and the flow hears it at once: until it knows, a tap would raise an output the
music does not use. The browser's session becomes active a
little after the page says the music plays (on the Windows runner the first answer said elsewhere and the next one,
a second later, here), so for the first second of the music an answer of elsewhere is asked again every 250 ms, and
a tap waits for it up to the end of that second instead of losing its Windows part. A switch of the output device
while the music sounds starts that second again: the browser's stream moves to the new default output, and its
session there may not be active at once. A tap that waits for that answer goes on waiting through a lead entry. When
the owner feeds the page's last report again with a new `routed`, the music still counts as silent 15 s after that
report itself.

A failed read (a COM error, or Windows changing between every two of the six passes of one reading, `Unsettled` in
`desktop/windows/volume.py`) reaches the flow as Windows unknown, and the owner reacquires. If it is the first read of
a raise by hand while the music plays, no gesture is open yet, so the next known reading takes off what rose meanwhile
(R7): that part of the raise drops audibly and sets no level, never louder. Accepted for now: on the Windows runner
one reading takes 0.07 ms (median of 50, #284's live test), so six passes that each differ are practically out of
reach, and a COM error is rarer still.

## The page and the owner (protocol 2)

- **The state.** The page holds `GET /api/volume/state?token=<token>`. An empty, stale or other-boot token answers at
  once; the current token waits up to 10 s for the next change. The answer carries, at the top level: `token`, `lead`,
  `leadPid`, `lastLeadPid`, `gainDb`, `levelDb`, `levels`, `raiseTimes`, `lastDrainAt`, `windowsDb`, `windowsPct`,
  `muted`, `deviceId`, `sounding`, `audible`, `routed`, `gesture`, `system`, `now` (`pending`, the return's step, went
  with #442). The page plays `gainDb`
  only while `lead` is true.
- **The report.** `POST /api/volume/page` with `{pid, gen, protocol: 2, sounding, appliedGainDb, moment, store}`,
  where `moment` is `{videoId, queue_id, pos, at, playing}` of the track that sounds, or null (#319: never the next
  track that has not started). The page reports at once when what sounds or the gain it plays changes, when a new
  owner answers, and every 5 s while the music sounds. `appliedGainDb` is the gain the page really plays, which the
  owner's lead entry after a swap in place compares with the gain it published.
- **The store.** `localStorage['adhd-player.volume-flow']` = `{gainDb, ceilingDb, levels, raiseTimes, lastDrainAt,
  windowsDb, deviceId}`. It is never renamed: the next run and an older page read it. The owner re-reads it from the
  page's report each time it starts leading, so a new run never starts louder; the worker keeps no volume file. Only
  the page the owner leads, or led last while it follows, writes it.
- **A swap in place** (M58). The old generation hands over the owner's state, its token, the track that sounds and
  the gain, plus the older fields an older page reads (`lastDb`, `ceilingDb`, `raiseTimes`, `lastDrainAt`), and tells
  the owner it leaves (`leaving: true`). The new generation reports under a new `gen` of the same `pid`. The flow
  settles an open gesture when the lead changes and keeps its level through the swap (R3), so a raise by hand just
  before an update is not lost (`tests/exe/test_volume_e2e_live.py` case i), and the music that plays on is not
  lowered (R7). The new generation plays the gain the old one played, which lags the published gain by the page's
  latency, so when Windows has not moved since, the owner's lead entry takes the higher of that and the gain the
  flow published before the swap: a tap's gain is not lost. The new generation's first report (the hello) goes out at once at
  the end of its code (`startVolume`), not with the 5 s heartbeat, and says whether the handed track sounds; the owner
  passes that to the flow in the same step as the lead entry (`page()` right after `adopt()`), and it calls
  `follow()` first whenever the page that leads is replaced (the `['follow', 'adopt', 'page']` sequences of
  `tests/volume/test_owner.py` `Lead`, and `tests/visual/swap.spec.mjs`). The leaving normally comes first, tens of
  ms before the hello: the flow keeps leading in that gap, up to 1 s, so a change by hand there is a gesture of the
  music that plays, not a new baseline that the lead entry would take off (`test_owner.py`
  `test_a_change_by_hand_between_the_leaving_and_the_hello_is_kept`). It makes no change of its own there (no tick:
  no drain or settle by quiet), because no code plays its gain until the new generation runs, and an older page never
  does (`test_the_wait_for_the_hello_makes_no_automatic_windows_set`). A gesture that would settle meanwhile settles at
  the hello's `follow()`. The new generation's lead entry takes the flow's own levels, raise times and drain time,
  not the store's: the page writes the store one latency after each state and stops at the leaving, so a level the
  flow set just before the swap (a hold or a raise by hand that settled by quiet, a first look) would be lost, and the
  next tap would raise over the level the listener had just chosen
  (`test_a_level_the_flow_set_just_before_the_swap_is_kept`). With no hello within 1 s, or a request only an older
  page makes (`GET` or `POST /api/volume`, `GET /api/volume-wait`), the owner follows; after such a request the next
  lead entry takes the store again, because an older page writes its own level there. A tap that comes after the
  owner follows, before the new generation leads, waits up to 1 s more for it; forwarded, that generation would leave
  it to the owner and nothing would rise.
- **A worker restart** (an update that changes worker code, applied by itself or by hand, or a crash). Before the
  worker exits for an update (`updates.restart_worker`), the owner settles an open gesture and publishes it, then
  follows: the page stores the level a raise by hand has just set, and the next owner's lead entry keeps it
  (`test_owner.py` `Retire`). If the helper that restarts the worker does not start, the worker runs on and its owner
  leads again (`unretire()`), from the flow's own levels. The new owner's first lead entry tells the flow it follows
  a restart (`adopt(restarted=True)`): while Windows still reads the `windowsDb` the earlier owner published to the
  store, on the store's `deviceId`, and the page says the music sounds, what the page was playing stays until the
  next silence, and what is over the level comes off then, unheard (`test_owner.py` `Restart`). So a raise
  under 0.5 dB or a raise by hand open at a crash is not taken off while the track plays; it has set no level, so it
  comes off at the next pause, with no like. A raise made while the worker is down (Windows reads something else) or
  another output comes off at the lead entry, as before. Accepted costs: a clamp the earlier owner published but the
  page had not played yet when the worker stopped is undone until the next silence, never louder than what the page
  was playing.
- **The store's ceiling.** `ceilingDb` is the level of the device the store names (`deviceId`). The owner passes it
  to the flow only for that device, or when the store names none (an older page's), so the speakers' level never
  becomes the headphones' at their first lead entry; a device with no level gets one at the first look (R8).
- **An older worker.** When the owner's routes answer 404 the page plays its stored gain, draws the scale from
  `GET /api/volume`, and a tap raises the gain alone by a third toward the stored level and reports
  `POST /api/volume-event` as before. It never sets Windows and never waits on `/api/volume-wait`. It checks the
  state route and `GET /api/volume` again every 5 s, not every 30 s as the design had it: the scale then follows a
  hand change within 5 s, a restarted worker's owner leads within 5 s, and the load is a fifth of the page before
  #285, which read `GET /api/volume` every second.
- **A guest** plays the gain it was handed or the stored one and never changes it: nobody leads it, and at full gain
  it would play louder than the listener's level on the same output. **A preview** keeps the stored gain and draws no
  scale. Neither polls the state, reports or writes the store.

## The scale

Along the bottom edge, no labels (the owner: the principle must be visible at a glance). Since 2026-12-31 (#329: the
owner found the old 36 px ruler with two stacked bars heavy, dated and hard to read) it is one light 4 px line in a
16 px strip, the mirror of the playback line at the top, on one axis: the Windows volume, 0-100% of the width. Bright
amber = what is heard (Windows x the player's gain); muted blue from there on = the rest of the Windows volume, which
the gain holds back; a faint track up to 100%. A short light tick standing on the line = the listener's level. So the
drain shortens the amber, and a tap moves the amber a third of the way to the tick. A light-blue dot under the line
still marks 50%, where Windows used to return to; it means nothing since #442, and #461 takes it out (with the exe
strip's dot, `VolumeStrip.cs`).
It is drawn from the owner's state, not draggable, and hidden while Windows is unknown. The visual claim "the volume
scale is a light line along the bottom edge" (tests/visual/support/truth.mjs) keeps it at most 16 px tall, flush with
the edge, with the 50% mark at the middle. The requirements of the scale are on #24.

## Parameters (volume/flow.py)

- A raise is a like from +0.5 dB (`RAISE_DB`); a lowering sets the level from 0.05 dB (`LOWER_DB`); a gesture settles
  4 s after its last change (`SETTLE_MS`).
- Drain: -0.04 dB (x0.995) a step (`DRAIN_DB`), only while the music is audible; floor -40 dB (`GAIN_FLOOR_DB`),
  ceiling 0 dB. How often follows how loud the music is heard (the owner 2027-01-01, #583: a loud volume comes down
  fast, and the quieter, the slower): every 10 s when heard 16 dB under Windows' 100% with the gain at 0 dB
  (`DRAIN_REF_BELOW_DB`), twice as often for every 6 dB louder and half as often for every 6 dB quieter
  (`DRAIN_HALVES_DB`), between every 2.5 s (`DRAIN_FAST_MS`, about 1 dB a minute, too slow to hear) and every 20 s
  (`DRAIN_SLOW_MS`); every 10 s while the Windows volume is unknown. Each raise in the last 10 minutes adds that
  interval again, at most every 2 min (M44).
- No return: nothing moves Windows but a tap's Windows part and a held key (R4). Until #442 a return brought Windows
  to 50% by 0.5 dB every 2 s and made up each step with the gain.
- Tap: +1/3 of what is left up to the level (linear), never past it, all the way when that third is under 1 dB
  (`TAP_MIN_DB`); the gain first, Windows for the rest, snapped down to whole steps of the sound card, or, when that
  leaves under 1 dB, the fewest whole steps that make 1 dB if they still end at or under the level. At the level
  (within 1 dB of it, `TAP_MIN_DB`, or when no whole step of the sound card fits that way) the same toward the
  system's top, Windows 100% at full gain (the endpoint's range top, `top_db`), the Windows part rounded up, never past
  100%; what it made heard becomes the level, the gain's part at once and the Windows part once its set landed (inside
  an open gesture, the gesture's level; a later lowering of the listener's in it sets what they heard after it). Nothing at the top
  (`no_room`). Its like is what rose: the gain's part and the Windows part as far as its set landed;
  nothing to raise (0.01 dB or less) answers `no_room` with no like.

## Diagnosis

`cache/volume.log` (git-ignored, on the PC only: it holds track ids): one JSON line per decision of the owner thread,
moved to `volume.log.1` at 2 MiB. While a reader holds the file on Windows the move waits and the lines still go in;
past 4 MiB the file starts over in place. Line kinds: `in` (a flow input that did something, with the state after it;
for `key_up`, `said` is what the tap said before its Windows set's result), `set` (every Windows set and its outcome),
`flow` (the flow's own notes: drain, settle, clamp, and `tap`: a tap's Windows part asked, then what landed and
its answer), `lead` (a change of lead, with why), `cmd` (each key command and its answer: for a tap, what it really
did), `legacy_set` (an older page's `POST /api/volume`), `device_event`, `reacquire`, `endpoint` and `routed` (the
device and where the page's audio goes), and `like`, `like_dropped`, `stale_cmd`, `stale_legacy_set`, `cmd_parked` (a
tap that waits for a swap, or for where the music that has just started plays), `report_dropped`, `swap_levels_dropped`
(an older page's request after a swap: the next lead entry takes the page's store), `error`.

## History

Before 2026-12-08 the gain was never applied to the audio (the page set `volume` on the backend object, not the
audio element), the key raised the system volume only up to a ceiling the system already sat at, and a raise at full
gain lost half to the system lowering. Until #285 every open page ran these rules itself and wrote the Windows volume
through `POST /api/volume`, guessing which changes were its own; the audit of 2026-12-29 traced the breaks of the
volume to that (ADR-0009). Until #286 the keys pressed Volume Up and Volume Down after every tap for Windows' flyout,
which moved Windows twice, and lowered Windows themselves during a hold, from 300 ms on. Until #443 a hold of the
volume key lowered Windows 2 points about every 90 ms. Until #442 the player brought
Windows back to 50% by itself, in steps the gain made up for (ADR-0013 says why that went).

## Known ideas, not planned

- **Louder than Windows 100%** (#25, M60, open): when the listener keeps tapping at Windows 100% and full gain, the
  player could go past it by its own gain above 0 dB, a boost that decays the faster the higher it is. Not planned: the gain stays at or under 0 dB, so Windows stays
  the listener's maximum. A tap there answers `no_room`.
