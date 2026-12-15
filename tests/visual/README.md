# Visual tests of the player window

The real `player.html` and `ui/*.js` are opened in a headless Chromium against a scripted stand-in for the worker.
A test brings the page to one state (a track plays, the worker has not answered, the listener skipped until nothing
was prepared, …) and then checks two things:

- **The picture.** A screenshot of the window is compared with the baseline in `baselines/<window>/<state>.png`.
- **The truth about the sound.** The sound is measured in the browser itself: every synthetic track is a pure tone
  of its own pitch and the page's audio goes through an analyser, so a test knows whether anything is heard, how
  loud, and which track it is. `support/truth.mjs` lists what the window owes the listener whatever the state, for
  example: when nothing is heard the window does not say "Now playing" and says why it is silent; the track that is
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

Every state runs in three windows: `wide` (1400×900, the timeline), `small` (1100×620) and `docked` (400×1040 on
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
`standin.loseAudio('amber')`, `standin.setWindows(51)`, `standin.press('altx')`, `standin.editPage(...)`), wait
for what should be heard (`player.untilHeard('amber')`, `player.untilSilentFor(2)`), then
`player.check('<state>')`. A state with sound passes `{ hold: seconds }`, which stops the track's clock at one
position so that the picture repeats. A new answer the page needs from the worker goes into
`support/standin.mjs`; a request the stand-in does not know fails the test, so the stand-in cannot silently fall
behind the page.

## In CI

`.github/workflows/visual.yml` runs the suite on every pull request, on every push to `main` and every three
hours, split over four machines (`--shard`), and merges their results into one report (the `visual-report`
artifact, with expected, actual and difference pictures for every failure).
