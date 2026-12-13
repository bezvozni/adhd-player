# Live editing of the player through Vite

Edit `player.html` and the open player changes at once, without a reload: the music, position and queue carry on.

The page already swaps a changed `player.html` in place (the live host at its top), but it learns about a change by
asking the worker once a second. This dev server pushes the change over Vite's websocket instead, so a saved edit
shows in well under 0.1 s, and Vite never reloads the page. Everything else (API, audio, icons) is passed through to
the running worker. Nothing here is used by the shipped player.

    cd dev/vite
    npm install
    npm run dev          # then open http://127.0.0.1:5173/ while the player worker runs on 8791

`PLAYER_WORKER` points at another worker, `PLAYER_PAGE` at another page file, `PLAYER_UI` at another folder of blocks.

Only one page should play at a time: close or pause the ordinary player window while the dev page is open.

## Check

    npm run check        # needs Playwright and Python; uses the mock worker in dev/live_ui_server.py

It plays generated tones, saves four edits (style, markup, code, style) to a copy of the page and one to a copy of a
block, and verifies that the page was loaded once, the same audio object kept advancing, the first edit showed in
under 0.9 s and the block edit did not re-run the page code.

## Limits

- A UI block (`ui/<name>.js`) is replaced on its own: the page loads the new file and mounts it with the old one's
  state, and the rest of the page code does not run again. So far one block exists, the algorithm panel. Everything
  still inside `player.html` is replaced as a whole: a code edit there re-runs the page code and hands the state over.
- An edit to the live host itself reloads the page, as in the shipped player.
