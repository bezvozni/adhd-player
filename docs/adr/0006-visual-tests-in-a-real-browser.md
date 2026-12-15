# ADR-0006: The player window is tested in a real browser, pictures and sound together

- **Status:** Accepted
- **Date:** 2026-12-14
- **Decided by:** the owner asked for it, issue #75

## Context

On 2026-12-14 the window and the sound disagreed for most of a day: the page looked as if a track was playing while
nothing was heard, an empty window said "Queue empty" while it waited for the worker, the track the listener had
skipped stayed on screen. No test could see it. `tests/page/test_player.cjs` runs the page code on a fake DOM: it
renders nothing and plays nothing. The browser checks in `dev/check_*.py` and `dev/vite/check.mjs` are run by hand,
compare no picture and do not ask what is heard.

## Decision

- The window is tested in `tests/visual/` with Playwright Test, a ready tool: it brings screenshot comparison,
  parallel workers, shards and a report with expected, actual and difference pictures.
- The page under test is the real `player.html` and `ui/*.js`, served unchanged. The page gets no hook, flag or
  branch for the tests.
- The worker is a stand-in inside the test process that answers the page's requests (`support/standin.mjs`). No
  port is opened and nothing reaches the network, so tests run in parallel and can never touch a running player. A
  request the stand-in does not know fails the test.
- Sound is measured, not assumed: every synthetic track is a tone of its own pitch and the page's audio goes
  through an analyser (`support/sound.mjs`). What the window owes the listener is written once, as claims over what
  is heard and what can be read (`support/truth.mjs`), and judged in every state.
- A claim that does not hold today is marked in its state with the number of its issue. The test fails when the
  claim starts to hold, so a mark is removed by the change that fixes the page.
- Baseline pictures are committed in `tests/visual/baselines/`. They are compared on Linux only, with the Chromium
  pinned in `package.json` and the fonts of the test's own packages (`support/fonts.mjs`), so a picture does not
  depend on the machine. Other systems run the same tests and judge the claims without comparing pictures.
- A baseline changes only together with the change that alters the look, recorded with `--update-snapshots` or by
  the `visual:update` label, and the author looks at the new picture.
- CI runs the suite on every pull request, on every push to `main` and on a schedule, split over shards.

## Alternatives

- A hosted picture service (Percy, Chromatic, Argos): pictures and their history leave the repository, CI needs an
  account and a secret, and it still would not know what is heard.
- More checks on the fake DOM of `tests/page/`: fast, but they cannot see layout (a status line that is clipped or
  hidden) and have no audio.
- Extending the Python browser checks in `dev/`: they would need separate tools for picture comparison, sharding
  and the report, which Playwright Test already has.
- Baselines for Windows as well, where the listener's window really runs: closer to the real look (Segoe UI), but
  nobody can record them without that system. It can be added as a second set on a Windows runner.

## Consequences

- **Pros:** a state that looks or sounds wrong fails a pull request with a picture; findings come with the facts
  they were judged on; a new state is a few lines.
- **Costs:** pictures in the repository (1.5 MB for the first 36), a Node toolchain beside the Python
  one, and a baseline to re-record whenever the look of a state changes on purpose. The pictures use an open font
  with the metrics of Segoe UI, not Segoe UI itself.

## Verification

- `tests/visual/states.spec.mjs` — the states, their claims and pictures.
- `tests/repo/test_layout.py` — CI runs the visual suite, and every state has a baseline for every window shape.
- `.github/workflows/visual.yml` — the suite on pull requests, on `main` and on the schedule.
