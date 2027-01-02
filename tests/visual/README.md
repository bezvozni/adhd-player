# Visual tests of the player window

The real `player.html` and `ui/*.js` are opened in a headless Chromium against a scripted stand-in for the worker.
A test brings the page to one state (a track plays, the worker has not answered, the listener skipped until nothing
was prepared, …) and then checks two things:

- **The picture.** A screenshot of the window is compared with the baseline in `baselines/<window>/<state>.png`.
- **The truth about the sound.** The sound is measured in the browser itself: every synthetic track is a pure tone
  of its own pitch and the page's audio goes through an analyser, so a test knows whether anything is heard, how
  loud, and which track it is. `support/truth.mjs` lists what the window owes the listener whatever the state, for
  example: when nothing is heard the window does not say "Сейчас играет" and says why it is silent; the track that is
  heard is the track in the window; the volume scale shows the gain the sound really has.

Nothing here touches a running player: no port is opened, every request is answered inside the test (the address
`127.0.0.1:18791` never reaches the network), tracks and audio are synthetic. The decision is
[ADR-0006](../../docs/adr/0006-visual-tests-in-a-real-browser.md).

## Run

```
cd tests/visual
npm ci
npx playwright install chromium      # once; in a container that already has Playwright's Chromium, skip this
npx playwright test                  # every state in three window shapes, in parallel
npx playwright test -g "queue is empty" --project=docked
npx playwright show-report report    # pictures, differences, traces of the last run
```

Every state runs in three windows (the layout measure below picks its own sizes): `wide` (1400×900, the timeline), `small` (1100×620) and `docked` (400×1040 on
a 1920×1080 screen, where the page turns into the playlist). Each test attaches `<state>-facts.json`: what was
heard, what the window showed and the verdict on every claim.

## Pictures

Pictures are compared only on Linux, where the baselines are made: the pinned Chromium, and the fonts from this
folder's packages instead of the machine's own (`support/fonts.mjs`; Selawik has the metrics of Segoe UI, which the
page asks for). On Windows and macOS the same tests run and judge the claims, and skip the comparison.

When a change is meant to alter the look of a state, record the picture again and commit it with the change:

```
npx playwright test --update-snapshots -g "queue is empty"
```

Without Linux at hand, put the label `visual:update` on the pull request: the `Visual baselines` workflow records
the baselines on the pull request's branch, commits them there and runs the suite once more against them. Look at
the new pictures in the diff before asking for review, the same as any other change. A commit made by a workflow
starts no checks by itself; the workflow starts the `Visual` check for it.

One claim is about sharpness (`support/sharp.mjs`, #408): no picture or video is drawn larger than its source. It
counts the pixels of the screen, so a dense display needs twice as many, and judges a video by the stream that the
stand-in for YouTube's player says it sends (`quality` of a video in `support/standin.mjs`). The size sweep below judges
it too.

## When a claim does not hold

A state whose window does not tell the truth today carries a `known` mark with the number of its issue:

```js
await player.check('paused-replaced-in-place', { known: { 'silence has a reason in the window': 79 } });
```

The test passes while the claim keeps failing, and fails as soon as the claim holds. So the change that fixes the
page removes the mark and records the new picture, and a mark can never outlive its issue. A claim that fails
without a mark is a finding: open an issue for it, then either fix the page or add the mark.

## Adding a state

Add a test to `states.spec.mjs`: script the stand-in (`standin.holdNext()`, `standin.ready(3)`,
`standin.loseAudio('amber')`, `standin.setWindows(51)`, `standin.press('altx')`, `standin.editPage(...)`,
`standin.replacePage(...)`, `standin.editBlock('track-stage', ...)`), wait for what should be heard
(`player.untilHeard('amber')`, `player.untilSilentFor(2)`), then `player.check('<state>')`. A state with sound passes `{ hold: seconds }`, which stops the track's clock at one
position so that the picture repeats. A new answer the page needs from the worker goes into
`support/standin.mjs`; a request the stand-in does not know fails the test, so the stand-in cannot silently fall
behind the page.

## Walks

The states cover the situations somebody thought of. `walks.spec.mjs` reaches the others: a walk is a sequence of
what a listener and a worker can do (skip, skip and take it back, pause and resume, Like, a track plays to its
end, the worker stops answering and answers again, a file goes missing, the system volume moves), drawn from a
seed (`support/walk.mjs`). After every step the window gets eight seconds to tell the truth again: the same claims
as in the states, without pictures.

```
npx playwright test walks                                    # the two walks every run repeats
WALK_SEED=20261214 WALKS=30 npx playwright test walks        # thirty new ones in each window
WALK_SEED=5007 WALKS=1 npx playwright test walks --project=small   # repeat one walk
```

A walk that fails names its seed, its steps and the claim, and attaches the facts and a picture. What it found gets
an issue, and the walk becomes a state in `states.spec.mjs`, so that the fix is checked on every pull request
(`like-while-waiting` and `paused-nothing-queued` started as walks). The step "the page is replaced in place" is
not a step of the walks yet (issue #138; #79 and #92, which it would have reported, are fixed).

## Smooth frames

The owner, 2027-01-01: the window's motion must be smooth, not jerky (#491). `frames.spec.mjs` plays a track with its
music video, live video, lyrics and notes, in the wide window and docked, slows the CPU 4× and counts for 16 s, inside
the page, every frame that came later than its turn of 1/60 s. It fails when more than 15% of the frames came late or
more than two frames took over 100 ms, and names the scripts of the long frames (Long Animation Frames); it also fails when anything
in the window carries a CSS `filter` or `backdrop-filter`, which the compositor draws again on every frame. It runs
alone on its machine (job Frames), one test at a time, because tests beside it would take its frames:

```
FRAMES=1 npx playwright test --project=frames --workers=1
```

Before #491 the wide window lost 20% of its frames this way (the card's blurred background); after it, under 1%. A
GitHub runner draws slower: 28% before, 8% after, hence the limit of 15%. The
docked window lost none even then: there the claim about filters is what guards it.

A second test in the same file judges track changes (#504): three skips, each after the next track has played eight
seconds, with its video stills sent 0.4 s late as YouTube's can be. From the first frame that shows the new track, its
clip and live screens must show a picture (their still or the playing video); the page loads the next track's stills
and cover while the track before it plays. Before #504 both screens stayed empty for about 0.4 s. The frames of the
2 s after each skip have a looser limit (40% late, one frame over 200 ms), because laying out the new card and making
its video frames still costs frames: 13% docked and 23% wide locally, before #504 as after it.

## The window's layout

The owner, 2026-12-31: the window should keep getting better at using its room at every size, with less empty space,
nothing laid over anything else and nothing cut off (#378). `layout.spec.mjs` opens six states (a track plays, the
music video is large, the music video cannot play, the listener pauses, a long title, waiting for the first track)
in a sweep of window sizes, each on a screen of its own, so both the timeline and the docked playlist are judged.
Every state stands early in its track, before the current track's card starts to slide out, which drops its rows by
design.
`support/layout.mjs` measures in the page what can be seen and judges it:

- **the window has no large empty area**: the largest rectangle with no text, picture (as painted, so a cover that
  leaves margins leaves them empty), video, drawn shape or bar in it, with a 12 px margin around each, covers at most
  `LIMITS.empty` (12%) of the window. On the timeline the room above each bar, up to the chart's top, is the chart's
  and counts as drawn: the chart's top is the session's highest keep chance (#501), so a lower bar leaves it by design
  (#403);
- **no text lies over another text**;
- **no text is cut off without an ellipsis** (a text that goes whole is not cut);
- **the page fits the window**;
- **a video shows no black bars**: a playing video's frame leaves at most 2% of its screen uncovered (#376). Bars
  inside a video's own picture the page pushes out of the screen itself (#380); from outside the frame they cannot
  be seen;
- **no picture or video is drawn larger than its source** (`support/sharp.mjs`, #408), judged here too. Three fixed
  sizes stand on dense screens (1920×1040 and 400×1040 at 2×, 1280×720 at 1.5×), drawn sizes draw a density, and
  the state "the music video cannot play" (the stand-in's video answers error 150, `fails`) keeps a screen's still in
  place of its video (#407, #416). A mark's `fixed` names its sizes as they are written, with screen and density.

```
npx playwright test layout                                      # the fixed sizes
LAYOUT_SEED=7 LAYOUT_SIZES=4 npx playwright test layout         # and four sizes drawn from a seed
npx playwright test layout -g "1100×620 on 1920×1080"           # one size
npx playwright test layout -g "at 2×"                           # the dense screens
```

Every test leaves its measures as `layout.json` and a one-line score in the run's summary, and a failing one leaves
a picture. A claim that fails today carries a mark in `KNOWN` with its issue: `when` tells that weak spot from the
measured facts wherever it shows, so a drawn size that meets it files no second issue, and `fixed` names the fixed
sizes and states where it shows today, where the test fails once the claim holds. So the fix removes the mark and
tightens `LIMITS` where it can. A scheduled run adds six sizes drawn from its run number, and what they find
becomes an issue like any finding.

## The page replaced in place

`swap.spec.mjs` replaces the page code while requests of the old code are still on their way, with the real
`#live-host` script, and checks that only the newer page acts on the sound: a late answer to the old code leaves the
newer page's track playing, old code that waited for its first track starts nothing, a window told to give way to
another one still gives way (issue #93), and a swap keeps the gain heard while the worker's volume owner goes on
leading the newer code (#285), including a gain the owner publishes between the leaving and the newer code's hello
(`standin.atLeaving`). A page replaced while it waited for the worker to name a track (its first one, "No
track ready", after a track ended, after a skip) starts the music by itself once a track is ready, one track at a
time, and the window tells the truth about it (issue #92). New page code that throws, at its start or after it took
the playing track over, leaves the previous code playing the same track with one voice: `playerLive.lastError` and
the notice say so, the keys still work, and the next good version swaps in (#178). A changed UI block
(`standin.editBlock`) is mounted with the old block's `state()` without replacing the page code, and a block version
that fails to mount leaves the previous one drawing. It takes no pictures and runs in the wide window only.
`standin.active` names another window as the one that plays.

## The volume owner

The stand-in plays the worker's volume owner (ADR-0009, [dev/volume-flow.md](../../dev/volume-flow.md)): it answers
`GET /api/volume/state` as a long poll and takes the page's reports on `POST /api/volume/page`, and once a report
comes it leads the page with the gain the report or the stored gain names. At an in-place swap it keeps leading
from the leaving until the newer generation's hello (1 s at most), then keeps its own level and the higher of its
published gain and the hello's, as `volume/owner.py` does. `standin.setGain(-9)` publishes a new
gain, `standin.lead(false)` stops leading, `standin.setWindows(51)` moves the system volume, and
`standin.oldWorker()` turns it into a worker from before the owner, which answers both routes with 404: the page
then plays its own stored gain and reports raises on `/api/volume-event` as before. `volume.spec.mjs` checks that the gain the owner publishes is the gain heard and
reported, that a gain the owner does not lead with is not played, and that against an older worker the page plays its
stored gain and draws the scale from `GET /api/volume`. It takes no pictures and runs in the wide window only.

## The playback guard

`playback/guard.mjs` (#434, dev/SPEC.md H10) is the owner's rule that playback never breaks, as a run. It is not a
Playwright test: it serves the stand-in worker over real sockets on the stand-in's port, as slow as the live worker
(one connection per request, `/api/next` 8-25 s, events 7-13 s, slow audio, Range answers capped at 1 MiB), plays
synthetic Opus that ffmpeg makes at the start, and skips at random for three minutes per seed while the page is
measured every 50 ms. It fails on a stall, a silence after the first start, a skip to a held file over 0.5 s, any
skip over 2.5 s, a skip that never sounds, a first track more than 3 s after the worker named it, or an undo: every
press carries the key's press time, as keys.py sends it, and sometimes two presses 0.8 s apart reach the page
together and in the wrong order, as when the worker was slow; they are two skips, never a skip and an undo (#445).
Once a run, a minute in, four presses come a second apart: before the worker's spares (#441) they used every option
of its last answer and a skip waited for the worker's next one, 6-20 s. Every press after a track is named must end
in a skip: a press that comes while a skip still waits for its track is kept and skips that track once it sounds
(#479), and that skip is timed from when it is taken; before that the page dropped such a press, and the guard
failed with a 10 s skip when the next press came. A skip is
timed from its first press, also when two reach the page within one 50 ms look (more presses before it sounds join
it), and it has sounded only when the page's current track
advances and is not the track left; a silence, stall or skip still open when the run ends fails as well. At the end
of the random presses it skips to a short track and lets it play out, so every run measures a change of track at a
natural end with the silence check, and it fails when no track ended by itself (#452; `ends` lists their recorded
silences in ms). Each run prints every skip (`each`: ms, `h` for a file held at the press, `xN` for a burst of N presses). Run it with
`node playback/guard.mjs [minutes] [seed ...]` (needs ffmpeg); CI runs `node playback/guard.mjs 3 11 4` in
`playback.yml`. On the page before #381, where a skip waited for the next file to arrive whole, it failed with a
51 s skip.

## Findings

A run on the schedule or on `main` that fails opens issues by itself (`support/findings.mjs`, the `Findings` job):
one issue for every finding, labelled `visual-finding`, with what is wrong, what was heard and shown, and the
command that repeats it. The same finding seen in several windows or walks is one issue. A finding that already
has an open issue gets a comment there instead, and one run opens five new issues at most. A walk that passes on
its retry is not a finding. `node --test support/findings.test.mjs` checks all of this offline against a recorded
report.

A new issue also gets the label `agent-ready`, from which the agents' task loop takes work: an agent then prepares
the fix as a draft pull request, and the owner decides whether it is merged. A comment on an existing issue changes
no labels.

## In CI

`.github/workflows/visual.yml` runs the suite on every pull request, on every push to `main` and every three
hours, split over four machines (`--shard`), and merges their results into one report (the `visual-report`
artifact, with expected, actual and difference pictures for every failure). A pull request and a push repeat
the same two walks in each window; a scheduled run takes forty new ones in each window, with its run number as the
first seed.
