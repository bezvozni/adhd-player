// M43: thin Electron shell around the existing web player (listener-approved direction).
// - one instance; a second launch focuses the first window
// - starts the existing local worker if it is not running, then shows http://127.0.0.1:8791/
// - closing the window hides it to the tray: music keeps playing; "Quit" in the tray exits the shell
//   (the background worker keeps preparing music, as it does without the app)
// Global shortcuts stay in the native AutoHotkey handler (M06/M35); account connection screens come later.
'use strict';
const {app, BrowserWindow, Menu, Tray, nativeImage, shell} = require('electron');
const {spawn} = require('child_process');
const backend = require('./backend');

let win = null, tray = null, quitting = false;

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show(); win.focus();
}

async function createWindow() {
  const root = backend.playerRoot({resourcesPath: process.resourcesPath});
  win = new BrowserWindow({
    width: 1200, height: 760, backgroundColor: '#0a0a0a', title: 'ADHD Player', show: false,
    webPreferences: {contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false},
  });
  win.once('ready-to-show', () => win.show());
  win.on('close', event => { if (!quitting) { event.preventDefault(); win.hide(); } });
  // Links to other sites open in the normal browser, never inside the player window.
  win.webContents.setWindowOpenHandler(({url}) => { shell.openExternal(url); return {action: 'deny'}; });
  win.webContents.on('will-navigate', (event, url) => {
    if (!url.startsWith(backend.PLAYER_URL)) { event.preventDefault(); shell.openExternal(url); }
  });
  await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(
    '<body style="background:#0a0a0a;color:#aaa;font:14px system-ui;padding:24px">Starting the player…</body>'));
  const state = await backend.ensurePlayer({root, spawn});
  if (state.ready) await win.loadURL(backend.PLAYER_URL);
  else await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(
    '<body style="background:#0a0a0a;color:#ddd;font:14px system-ui;padding:24px">The local player did not start.' +
    '<br><small>Tried: ' + (state.command || 'existing worker') + ' music.py ensure-worker in ' + root + '</small></body>'));
}

function createTray() {
  tray = new Tray(nativeImage.createEmpty());
  tray.setToolTip('ADHD Player');
  tray.setContextMenu(Menu.buildFromTemplate([
    {label: 'Show player', click: showWindow},
    {type: 'separator'},
    {label: 'Quit', click: () => { quitting = true; app.quit(); }},
  ]));
  tray.on('click', showWindow);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', showWindow);
  app.on('before-quit', () => { quitting = true; });
  app.whenReady().then(() => { createTray(); return createWindow(); });
  app.on('window-all-closed', event => event.preventDefault?.());
}
