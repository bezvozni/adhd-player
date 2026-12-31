# UI blocks

A block is a part of the player page kept in its own file, `ui/<name>.js`, so it can be replaced on its own: when the
file changes, the open page loads the new version and mounts it with the state of the old one. The rest of the page
code does not run again and the music carries on. This works in the shipped player (the page asks the worker for
`/api/ui-blocks` every two seconds, and skips a turn while its previous request is unanswered, #103) and at once under
the dev server in `dev/vite/`.

## Contract

    export function mount(host, saved) { ...; return { render, state, ... } }

- `host` is everything the block gets from the page; `BLOCK_HOSTS` in `player.html` lists it per block. A block
  reaches the page only through `host`, and imports nothing (the page tests evaluate the file as plain code). A name
  of the page used directly would work only until the first in-place update: the newer page code runs inside
  `new Function()`, so its names are not globals, and the block would keep reading the first page's state (#141).
  The page tests mount every block in a world without the page's names to check this.
- `saved` is what the previous version's `state()` returned, or nothing on the first mount.
- `render()` draws the block; the page calls it after mounting and whenever its own data changes.
- `refresh()`, when a block has one, reads the block's data from the worker; the page calls it after loading the block.
  `host.api` reads take turns with the page's other window reads on one connection to the worker, in the order asked
  (the track screens' read for the track on show goes first; a read not done 20 s after its turn began is aborted);
  a request with a body goes at once (#364). So a block keeps one read open at a time, skips a tick while it is open,
  and does not count on a quick answer.
- A block starts no timers and calls no `addEventListener`: the page calls into it. It may set an event property
  (`onclick`, `onwheel`, `onload`) on a node of its own part: a property holds one handler, so a newer version
  replaces it instead of adding a second.
- `dispose()`, when a block has one, runs before a new version is mounted: the block removes what it built.
  `remounted()` then runs on the new version, to draw again. A new version that throws while it mounts or draws is
  disposed, and the previous version stays and draws again (`render()`, `remounted()`), so a block must be able to
  draw again after its own `dispose()`.
- An error inside a block is logged by the page, and the call returns nothing, as when the block is not loaded yet:
  playback around it carries on (issue #168).
- State that tests or other parts of the page read can stay in the page and come in through `host` (the queue view
  does this with `host.view` and `host.chartNodes`); values of the page that change are read through functions
  (`host.cur()`), never copied at mount.

## Blocks

| File | Part of the page |
|---|---|
| `algo-panel.js` | How the player picks: the panel under the timeline |
| `usage-rows.js` | Status rows: the Drive archive, ffmpeg when it needs the listener, Jev and Codex usage in the queue's top line; the player's resources in the diagnostics (`?dev`) |
| `selection-lab.js` | The selection lab in the diagnostics (`?dev`) |
| `queue-view.js` | The queue: the timeline chart with its track cards, and the vertical list of the same queue |
| `track-stage.js` | The current track's card behind its text: the track's own background, from its cover or its name (#264) |
| `track-screens.js` | The current track's media screens: music video, live performance, lyrics, Genius notes (#266) |

## Moving the next part out

Take a part with few ties to the rest, move its functions into `mount`, pass what it reads through `host`, leave thin
wrappers in the page under the old names, and hand its state over in `LIVE.handover` through `blocks`.
