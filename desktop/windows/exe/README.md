# ADHDPlayer.exe (M58)

One Windows executable for the whole player, a few MB. The exe is the shell (window, tray, autostart) and the
player's own code; the player itself stays plain files beside it, so a change to `player.html` or the Python worker
needs no exe rebuild. It carries no other program: Python, its packages and ffmpeg are found on the PC or downloaded
from their official sources on the first start (see "Python" and "ffmpeg" below).

## Why this wrapper

A thin C# WinForms + WebView2 shell, compiled by the `csc.exe` that ships with Windows (.NET Framework 4.x):

- **One exe that unpacks once beside itself** (the listener's December 5 requirement). Electron's portable target and
  PyInstaller/Nuitka one-file builds unpack into a temp folder on every start.
- **No new toolchain**: no Node, Rust or .NET SDK. Only the helper for the keys over administrator windows ([ADR-0008](../../../docs/adr/0008-keys-over-administrator-windows.md)) needs Visual Studio's C compiler; a build without it has no such menu item. Local build and CI build take about a minute after the first download.
- **Small shell**: the window is the WebView2 runtime already in Windows 10/11; the exe's size is the player's own
  code. Python, ffmpeg and rclone are not in it: see "Python", "ffmpeg" and "Google Drive sign-in" below.
- **Least rewrite**: the worker, `desktop/` adapter, pycaw volume and the player keys
  (`desktop/windows/hotkeys/keys.py`, Python, Raw Input; AutoHotkey was dropped on 2026-12-08) run unchanged on the
  player's own Python.

Alternatives stay available: the Electron shell (`desktop/main.js`) and the Chrome PWA window (`music.py player`).

## Build

On Windows with any Python 3:

    python desktop/windows/exe/build.py          # -> desktop/windows/exe/dist/ADHDPlayer.exe
    python desktop/windows/exe/build.py --lock   # after a change of runtime-requirements.txt (any OS, needs pip)

CI (`.github/workflows/windows-exe.yml`) builds it on every PR that touches the player, smoke-tests it and keeps the exe
as the `ADHDPlayer-exe` artifact. Pushing a tag `exe-v*` publishes it as a GitHub Release to download by hand, never
marked as the latest; the running exe does not take that release as an update (it takes only `exe-<commit>`, see below).

## Layout after the first launch

    ADHDPlayer.exe
    player\                   the player source; your data (cache, auth, state, library) is created here
    player\runtime\python     the player's own Python 3.11 and its packages, downloaded on the first start
    player\runtime\tools      a separate copy of ffmpeg when there is one (MUSIC_TOOLS)
    player\webview            the window's own browser profile (autoplay allowed)
    player\window.txt         where the window was left (x,y,width,height,maximized)
    player\shell.log          what the shell did

A different exe always writes `player\runtime\`, and the player files only when it is newer than the files already
there (see "What a different exe writes into `player\`" below); data folders are never in the payload and are never
touched.

## Python

The exe carries no Python ([ADR-0005](../../../docs/adr/0005-exe-carries-no-python.md)). Before the worker starts,
the shell (`Runtime.cs`) looks at `player\runtime\python`:

- **Nothing there (a first launch):** it downloads the official embeddable Python from python.org and the packages
  from PyPI, about 27 MB together, and the window shows the progress. It needs the internet once and takes about a
  minute. Without a connection the window says so and tries again every 30 seconds for ten minutes; after that the
  next start of the exe tries again.
- **A Python is there** (it came inside an older exe): it stays, and nothing is asked. Packages whose locked version
  differs are replaced, the rest are left alone.
- **Everything matches the lock:** nothing runs; the start is as fast as before.

What exactly is downloaded is in `desktop/windows/runtime-lock.json`: the Python archive and one wheel per package,
each with its address and SHA-256. A file that does not match is deleted and never unpacked. The runtime is made in
`player\runtime\python.partial` and renamed when it is complete, so an interrupted first launch simply starts again.
The packages are unpacked by `desktop/windows/runtime_packages.py` (standard library only, no pip).

The player always uses this copy and never a Python installed on the PC: the packages are built for one exact
Python version, and a system Python can change or disappear under the player.

An exe from before this change refuses to replace itself with a download under 10 MB. It reaches this small exe
through an exe that checks a download by the release's size and SHA-256 instead (issue #68); a player that missed
that one is updated by replacing `ADHDPlayer.exe` by hand once.

To add or update a package: edit `runtime-requirements.txt`, run `build.py --lock`, commit both. No new exe is
needed: the packages are installed when the worker restarts after that update (`updates.py`), or at the next start
of the exe.

## ffmpeg

The exe carries no ffmpeg ([ADR-0002](../../../docs/adr/0002-exe-carries-no-ffmpeg.md)): two static programs were
60 MB of a 111 MB exe. The worker settles on one when it starts (`ffmpeg_tool.py`):

1. a copy in `player\runtime\tools\ffmpeg\bin`, which an older exe unpacked or the listener asked for, is used first
   and never questioned;
2. otherwise the system ffmpeg, when it is 5.0 or newer and has ffprobe and https;
3. with no ffmpeg at all the player installs the latest stable one without a question: `winget install
   Gyan.FFmpeg.Essentials` for this Windows user, or, when winget is missing or fails, a separate copy downloaded
   into the player's folder from the release builds of gyan.dev (the Windows builds ffmpeg.org links to; the download
   is checked against its published SHA-256);
4. a system ffmpeg that does not fit keeps being used, the page's status row says so, and the tray menu asks: update the
   system one, put a separate copy into the player's folder, or leave it. The listener's own installation is never
   changed without that answer.

The tray menu shows which ffmpeg is in use and offers the separate copy at any time. `MUSIC_NO_INSTALL=1` in the
environment stops the player from installing anything by itself.

## Google Drive sign-in

The exe carries no rclone ([ADR-0003](../../../docs/adr/0003-drive-sign-in-without-rclone.md)); the sign-in is the
player's own code in `drive_audio.py`. "Google Drive: войти" in the tray menu (the red row in the page only points there, #563) opens
Google's consent in the browser; the answer comes back to a one-time address `http://127.0.0.1:<port>/` and the token
is saved in `player\state\drive\rclone.conf` (the name and format rclone used, so an older login keeps working). The
player renews the token itself at Google's token endpoint.

- The sign-in uses the OAuth client saved in the login, or `player\state\drive\oauth-client.json`
  (`dev/drive-connection.md`). Without either the menu says "нужен файл клиента OAuth".
- An older exe unpacked `player\runtime\tools\rclone`. Nothing uses it now; it can be deleted.

## The window frame

`Frame.cs` replaces the Windows title bar with our own slim dark one: the playing track on the left, and on the right
dock right, minimize, maximize/restore and close (close hides; the music keeps playing). Underneath it is still a normal
resizable window, so dragging the bar snaps to screen edges, Win+arrows work, and the 4 px edge resizes. "Dock right"
makes a 400 px wide full-height column at the right edge of the screen, like a compact desktop music player; pressed
again it returns. The first launch opens docked; later launches reopen where the window was left.

`VolumeStrip.cs` draws the volume at the bottom of the window (#425): the page does not, because the shell tells it
before its scripts run (`ADHD_NATIVE_VOLUME`). Two lines, each with its label and value: «система», the Windows volume,
the most the player can play; «слышно», what is really heard with the player's own gain; a light tick across both for
the listener's own level and a dot at the 50 % Windows returns to. Every mark is on the Windows slider's axis (34.32 dB
a decade). It reads only `GET /api/volume/state` and never writes. The title bar and the strip are the exe's own parts:
both sit on the exe's background with a seam line where they meet the page, so the web part is what lies between.
With a worker that has no volume owner (older than the owner thread) the strip stays blank and the page, told by the
shell, draws none either: the exe and the worker ship from the same commit, so this happens only with a hand-mixed pair.

`KeyCommands.cs` is the skip key's straight way to the page (#540): a message-only window titled «ADHD Player key
commands» takes the skip key's commands from keys.py (the press's `altx`, since #551 the hold's `skimstart` and
`skimstop`, and since #575 the shortcut's `altxundo`) (`WM_COPYDATA`, before the keys post it to the worker) and the shell hands
it to its page as a web message, so a worker busy with a selection never holds a skip back. The worker still gets the
command; the page drops the copy that comes second by its press time. An older exe has no such window, and the keys then
reach the page through the worker alone, as before.

## What a different exe writes into `player\`

The folder has two writers: the exe (its payload holds the player files of the commit it was built from) and the
updates from `main`, which record their commit in `player\.source-sha` and never write `runtime\`. `Payload.cs`
decides at every start of an exe whose id differs from `player\.payload-id`:

- `runtime\` is always written: it belongs to the exe.
- The player's own files are written only when the exe is the newer of the two. A folder that was updated from `main`
  after the exe was built keeps its files and its `.source-sha`, so an exe update is not followed by a second update
  and one more worker restart.
- An exe that was built before the one that last unpacked there (`player\.payload-built`) writes nothing.
- A file that a running worker holds open is kept, listed in `player\.payload-retry` and written at a later start.

To make a test build unpack everything beside an updated folder, delete `player\.source-sha` first.

## Updates

Updates install themselves (the owner, 2027-01-01, #486): the listener never has to think about them. The window has
no update pill, and the tray's **Обновления** holds no buttons: it shows which versions run (the interface and the
worker, each with when it began, and the exe), what is under way ("Есть обновление: встанет само", "Скачиваю exe: 46 /
116 МБ", "Новый exe скачан: встанет при выходе или при следующем запуске", an error), and one checkbox,
**«Агрессивные обновления»**. The worker (`updates.py`, the worker's `/api/update`) checks GitHub `main`: a checkout
(`--root`) with `git fetch` and `git merge --ff-only`; the folder the exe unpacked through the GitHub API with a
read-only token in `github-token.txt` beside the exe (or `state/github-token.txt`). The token comes from the tray's
**GitHub (обновления): войти** (`GitHubLogin.cs`): GitHub's device flow for the "ADHD Player updates" GitHub App
(Contents: read-only, installed only on this repo, device flow on, user-token expiration opted out). The exe shows a
short code, opens github.com/login/device, and writes the token to `state/github-token.txt`; **выйти** deletes it. The
app's public Client ID is built in (`ClientIdBuiltIn`) or read from `github-client-id.txt` beside the exe.

- **The page** (`auto_web` in `state/update-settings.json`, on by default): commits that change only the page apply at
  once; the open page swaps itself.
- **The worker** (`auto_core`, on by default since #486): commits that change Python apply at the player's start or
  at a quiet minute, then the worker restarts; never mid-track (#368). Both settings stay in the file for whoever
  edits it, and the menu no longer shows them.
- **The exe itself** from Releases: CI publishes `exe-<commit>` when the shell on main differs from the newest such
  release (an older commit never replaces a newer release). The exe downloads it to `player\cache\exe-update.part`
  (never under an exe name: a download that was cut off must not look like the program) and checks the file against
  the release's size and SHA-256 (`Download.cs`: a short or different download is deleted and the running exe stays).
  A start removes what an interrupted download left, also the `ADHDPlayer.new.exe` that older versions kept beside
  the exe. Quitting the player cancels a download, so no new window opens after "Выход"; nothing else cancels one.
  An older exe's `state/exe-cancelled.txt` is deleted at start.
- **Without «Агрессивные обновления»** (#485) the exe updates itself quietly: a new release is downloaded and checked
  while the player runs (`SelfUpdate.Stage`, the same checked download) and kept as `player\cache\exe-staged.bin`
  with a note of its tag, size, digest and publish time (`exe-staged.txt`). It takes the exe's place when the
  listener quits ("Выход"), so the next start is the new exe, or, when the player was not quit (a shutdown), at the
  next start before anything opens. The swap checks the file against its note again and takes only a release
  published after the running exe was built; anything else is deleted. The tray's tooltip says nothing of it, and the
  music is never cut for it. The old `auto_exe` setting (a swap between tracks, which reopened the window) is no
  longer read by the exe (#486).
- **«Агрессивные обновления»** (off by default, #444): every update applies as soon as it is out, mid-track too. The
  worker checks `main` every minute and applies page and worker changes at once (`updates.py`, rule U25 in
  `updater/rules.py`); the exe asks Releases every minute and swaps to a new `exe-<commit>` at once; the new one
  starts with `--replace` (`SelfUpdate.cs`). While it downloads, the tray's tooltip reads "Обновляю exe · 46 / 116 МБ".
  A swap that failed waits 10 minutes before it is tried again.

Above the settings the menu shows the versions: the commit the interface and the worker run, each with the time it
began (the worker's `versions` in `/api/update`; an older worker shows none), and the exe's own release.

## Flags

- `--background` start the worker and the tray icon only (used by "Start with Windows")
- `--root <folder>` run the player from another folder, e.g. a git checkout, with this exe's runtimes
- `--extract-only`, `--prepare` (unpack, get Python and its packages, exit), `--no-window [--wait N]` used by the
  CI smoke test

The exe always runs its own worker from `player\`. A worker from another folder that answers on 127.0.0.1:8791 (seen
by `/api/ping` root and pid) is stopped; if this exe has no data yet, that folder's data is copied in once
(`Migrate.cs`).

## Not yet

- The style model (sentence-transformers) is not downloaded: it would add about 1 GB.
- The exe is unsigned, so SmartScreen warns on first start.

## The tray menu

Everything that is not the web page is in the tray icon's right-click menu: show/hide the player; sign-ins (Google
Drive: renew or make the login in the browser; YouTube Music: inside the exe's own window, so no Firefox is
needed, cookies saved to `state/accounts/cookies.json`, or through the music Firefox profile when Firefox exists;
GitHub for updates); the update menu; **Вид окна** (#564: «Сам, по форме окна», «Шкала времени» or «Список», kept in
`player\state\display-mode.txt`; the page reads it before its scripts run, `window.ADHD_DISPLAY_MODE`, and follows a
change at once); start with Windows; open the player folder; quit. Hovering the icon shows the
track that plays, what needs a sign-in and what the player costs the computer (`Accounts.cs`, worker
`/api/accounts`). The exe names itself on that poll (`?exe=<pid>&webview=<exe folder>\player`, #253), so the CPU and
memory figure counts the exe and its window's WebView2 as well as the worker, also when the worker runs from another
folder (`--root`, `ADHD_PLAYER_ROOT`).
