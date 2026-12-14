// Vite plugin: live editing of the real player page.
//
// The player already swaps a changed player.html into the open page without reloading (the "live host" script at
// the top of player.html), but it notices a change by asking the worker once a second. Under this dev server the
// change is pushed over Vite's websocket instead, so a saved edit shows at once, and the page is never reloaded:
// the music, position and queue carry on. Everything except the page itself is passed through to the worker.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

// The live host starts one polling loop. These two edits, applied only to the copy this server sends, let the
// pushed event run a single extra check without starting a second loop.
export const HOST_PATCHES = [
  ['async function check(){', 'async function check(once){'],
  ['    nativeTimeout(check,1000);\n  }', '    if(!once) nativeTimeout(check,1000);\n  }\n  live.poke=()=>check(true);'],
];
const CLIENT = `<script type="module" id="live-edit-client">
if(import.meta.hot) import.meta.hot.on('player:changed',()=>window.playerLive?.poke?.());
</script>`;

export function devPage(html) {
  for (const [from, to] of HOST_PATCHES) {
    if (!html.includes(from)) throw new Error('live-player: the live host changed, update HOST_PATCHES: ' + from);
    html = html.replace(from, to);
  }
  return html.replace('</head>', CLIENT + '\n</head>');
}

export default function livePlayer({ page }) {
  const file = resolve(page);
  let stamp = 0;
  return {
    name: 'adhd-live-player',
    configureServer(server) {
      server.watcher.add(file);
      server.middlewares.use(async (req, res, next) => {
        const path = (req.url || '').split('?')[0];
        if (path === '/api/ui-version') {           // answered here so the version and the pushed event agree
          res.setHeader('Content-Type', 'application/json'); res.setHeader('Cache-Control', 'no-store');
          return res.end(JSON.stringify({ v: 'dev-' + stamp }));
        }
        if (path !== '/' || req.method !== 'GET') return next();
        try {
          const html = await server.transformIndexHtml('/', devPage(readFileSync(file, 'utf8')));
          res.setHeader('Content-Type', 'text/html; charset=utf-8'); res.setHeader('Cache-Control', 'no-store');
          res.end(html);
        } catch (error) { next(error); }
      });
    },
    handleHotUpdate({ file: changed, server }) {
      if (resolve(changed) !== file) return;
      stamp++;
      server.ws.send({ type: 'custom', event: 'player:changed' });
      return [];                                     // handled: no full reload
    },
  };
}
