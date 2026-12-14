# UI blocks

A block is a part of the player page kept in its own file, `ui/<name>.js`, so it can be replaced on its own: when the
file changes, the open page loads the new version and mounts it with the state of the old one. The rest of the page
code does not run again and the music carries on. This works in the shipped player (the page asks the worker for
`/api/ui-blocks` every two seconds) and at once under the dev server in `dev/vite/`.

## Contract

    export function mount(host, saved) { ...; return { render, state, ... } }

- `host` is everything the block gets from the page; `BLOCK_HOSTS` in `player.html` lists it per block. A block
  reaches the page only through `host`, and imports nothing (the page tests evaluate the file as plain code).
- `saved` is what the previous version's `state()` returned, or nothing on the first mount.
- `render()` draws the block; the page calls it after mounting and whenever its own data changes.
- A block owns no timers or listeners: the page calls into it.

## Blocks

| File | Part of the page |
|---|---|
| `algo-panel.js` | How the player picks: the panel under the timeline |

## Moving the next part out

Take a part with few ties to the rest, move its functions into `mount`, pass what it reads through `host`, leave thin
wrappers in the page under the old names, and hand its state over in `LIVE.handover` through `blocks`.
