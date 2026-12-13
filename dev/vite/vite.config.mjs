// Dev server for editing the player live: `npm run dev` here, then open http://127.0.0.1:5173/.
// PLAYER_WORKER = where the running player worker answers (default: the real one on 8791).
// PLAYER_PAGE   = the page file to edit (default: player.html in the repository root).
// PLAYER_UI     = the folder of UI blocks to edit (default: ui/ in the repository root).
import { defineConfig } from 'vite';
import { fileURLToPath } from 'node:url';
import livePlayer from './live-player.mjs';

const worker = process.env.PLAYER_WORKER || 'http://127.0.0.1:8791';
const page = process.env.PLAYER_PAGE || fileURLToPath(new URL('../../player.html', import.meta.url));

const ui = process.env.PLAYER_UI || fileURLToPath(new URL('../../ui', import.meta.url));

export default defineConfig({
  appType: 'custom',
  plugins: [livePlayer({ page, ui })],
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    // Everything that is not the page or Vite's own files goes to the worker: API, audio, icons.
    proxy: { '^/(?!$|@|node_modules/|__)': {
      target: worker, changeOrigin: true,
      // The worker only accepts its own page as the caller.
      configure: (proxy) => proxy.on('proxyReq', (req) => { if (req.getHeader('origin')) req.setHeader('origin', worker); }),
    } },
  },
});
