# ADHDPlayer.exe (M58)

One Windows executable for the whole player. The exe is the shell (window, tray, autostart, bundled runtimes); the
player itself stays plain files beside it, so a change to `player.html` or the Python worker needs no exe rebuild.

## Why this wrapper

A thin C# WinForms + WebView2 shell, compiled by the `csc.exe` that ships with Windows (.NET Framework 4.x):

- **One exe that unpacks once beside itself** (the listener's December 5 requirement). Electron's portable target and
  PyInstaller/Nuitka one-file builds unpack into a temp folder on every start.
- **No new toolchain**: no Node, Rust or .NET SDK. Local build and CI build take about a minute after the first download.
- **Small shell**: the window is the WebView2 runtime already in Windows 10/11; the exe's size is the payload
  (embedded Python, packages, ffmpeg).
- **Least rewrite**: the worker, `desktop/` adapter, pycaw volume and the player keys (`hotkeys/keys.py`, Python,
  Raw Input; AutoHotkey was dropped on 2026-12-08) run unchanged on the bundled Python.

Alternatives stay available: the Electron shell (#68, `desktop/main.js`) and the Chrome PWA window (#79).

## Build

On Windows with Python 3.11 x64:

    python desktop/windows/exe/build.py          # -> desktop/windows/exe/dist/ADHDPlayer.exe
    python desktop/windows/exe/build.py --no-ffmpeg

CI (`.github/workflows/windows-exe.yml`) builds it on every PR that touches the player, smoke-tests it and keeps the exe
as the `ADHDPlayer-exe` artifact. Pushing a tag `exe-v*` publishes it as a GitHub Release.

## Layout after the first launch

    ADHDPlayer.exe
    player\                   the player source; your data (cache, auth, state, library) is created here
    player\runtime\python     embedded Python 3.11 with runtime-requirements.txt
    player\runtime\tools      ffmpeg (MUSIC_TOOLS)
    player\webview            the window's own browser profile (autoplay allowed)
    player\window.txt         where the window was left (x,y,width,height,maximized)
    player\shell.log          what the shell did

A newer exe unpacks its code over `player\`; data folders are never in the payload and are never touched.

## The window frame

`Frame.cs` replaces the Windows title bar with our own slim dark one: the playing track on the left, and on the right
dock right, minimize, maximize/restore and close (close hides; the music keeps playing). Underneath it is still a normal
resizable window, so dragging the bar snaps to screen edges, Win+arrows work, and the 4 px edge resizes. "Dock right"
makes a 400 px wide full-height column at the right edge of the screen, like a compact desktop music player; pressed
again it returns. The first launch opens docked; later launches reopen where the window was left.

## Updates in the title bar

The pill left of the window buttons shows whether GitHub `main` is ahead of the player (`updates.py`, the worker's
`/api/update`). A checkout (`--root`) is checked with `git fetch` and updated with `git merge --ff-only`; the folder
the exe unpacked uses the GitHub API with a read-only token in `github-token.txt` beside the exe (or
`state/github-token.txt`). The token comes from **Войти через GitHub** in that menu (`GitHubLogin.cs`): GitHub's
device flow for the "ADHD Player updates" GitHub App (Contents: read-only, installed only on this repo, device flow
on, user-token expiration opted out). The exe shows a short code, opens github.com/login/device, and writes the token
to `state/github-token.txt`; **Выйти** deletes it. The app's public Client ID is built in (`ClientIdBuiltIn`) or read
from `github-client-id.txt` beside the exe. The menu holds the auto-update settings (`state/update-settings.json`):

- **web part** (on by default): commits that change only the page are applied at once; the open page swaps itself.
- **worker logic** (off by default): commits that change Python are applied right after a track ends or is skipped,
  then the worker restarts.
- **the exe itself** from Releases: CI publishes `exe-<commit>` when the shell changes; the exe downloads it, checks
  the file against the release's size and SHA-256 (`Download.cs`: a short or different download is dropped and the
  running exe stays), swaps itself between tracks and the new one starts with `--replace` (`SelfUpdate.cs`).

## Flags

- `--background` start the worker and the tray icon only (used by "Start with Windows")
- `--root <folder>` run the player from another folder, e.g. a git checkout, with this exe's runtimes
- `--extract-only`, `--no-window [--wait N]` used by the CI smoke test

The exe always runs its own worker from `player\`. A worker from another folder that answers on 127.0.0.1:8791 (seen
by `/api/ping` root and pid) is stopped; if this exe has no data yet, that folder's data is copied in once
(`Migrate.cs`).

## Not yet

- The style model (sentence-transformers) is not bundled: it would add about 1 GB.
- The exe is unsigned, so SmartScreen warns on first start.

## The tray menu

Everything that is not the web page is in the tray icon's right-click menu: show/hide the player; sign-ins (Google
Drive: renew or make the rclone login in the browser; YouTube Music: inside the exe's own window, so no Firefox is
needed, cookies saved to `state/accounts/cookies.json`, or through the music Firefox profile when Firefox exists;
GitHub for updates); the update menu; start with Windows; open the player folder; quit. Hovering the icon shows the
track that plays and what needs a sign-in (`Accounts.cs`, worker `/api/accounts`).
