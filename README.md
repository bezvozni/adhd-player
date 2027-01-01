# ADHD Player

[![Tests](https://github.com/bezvozni/adhd-player/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/bezvozni/adhd-player/actions/workflows/tests.yml)
[![Visual](https://github.com/bezvozni/adhd-player/actions/workflows/visual.yml/badge.svg?branch=main)](https://github.com/bezvozni/adhd-player/actions/workflows/visual.yml)
[![ADR](https://github.com/bezvozni/adhd-player/actions/workflows/adr.yml/badge.svg?branch=main)](docs/adr/README.md)

*Music That Works*: a desktop music player for focused work. It sits on top of streaming services, picks modern
(2022+) tracks without distracting vocals, plays them from complete local files, and learns from what you listen
through, like and skip. Two keys control it from any app.

This is a personal project that runs on Windows. Other systems can run the worker, the page and the tests, without
the global keys and system volume. Selection is still being tuned.

## How it works

- **Sources.** A background worker (`worker.py`) takes turns between source jobs (`sources/`): YouTube Music home
  shelves and radio, and its public charts, moods and new releases; Spotify search, recommendations, saved and top
  tracks, recently played, playlists and artist catalogues; SoundCloud search, related tracks and playlists.
  YouTube Music, Spotify and SoundCloud are on by default; TikTok is opt-in. `MUSIC_PLATFORMS` picks the platforms,
  e.g. `MUSIC_PLATFORMS=youtube` or `MUSIC_PLATFORMS=youtube,spotify,soundcloud,tiktok` (`platform_scope.py`). The
  older YouTube Music sources (recommendations, search, user playlists, references, library, new releases) stay in
  `sources/` but get no turns.
- **Rules.** Every candidate is judged by `music.verdict()`: official release, no content farm, modern original
  (`rules/modernity.py`) and no distracting vocals (`rules/vocal.py`), from release years, lyrics, titles and the
  artist's other songs.
- **Queue.** Tracks are downloaded whole and checked before they play (`local_audio.py`, `drive_audio.py`), so a
  slow network never interrupts a track. The page `player.html` plays the queue that `player.py` keeps in SQLite and
  reports what really happened: start, progress, end, skip.
- **Learning.** Listening time, likes and skips feed the next picks (`retention.py`, `diversity.py`, `feedback.py`).
  A track you listen to the end is kept in `library/`.

## Keys (Windows)

The keys only listen (Windows Raw Input), so they keep working as usual in other apps and count only when pressed
alone: Ctrl+C never touches the player. A mouse button or the wheel used while left Ctrl is down, or a key or a mouse
button already held when it goes down (Ctrl during a drag), cancels its tap. Over administrator windows the helper
hands over keys only, so there Ctrl+click still raises, unless Windows lets the keys read the mouse buttons over that
window.

| Key | Tap | Hold |
|---|---|---|
| Right Ctrl | next track, as the key goes down; a second tap within 200 ms brings the previous one back, 30% further on, or where it is if it never stopped. Used in a shortcut with another key, it takes its skip back | 600 ms: skim on through tracks while the player window shows (let go to stay on the one that sounds); with the window hidden, back to the track you were on, and pause / resume |
| Left Ctrl | louder by a third of what is left up to your level, never past it; at your level it raises the level by a third of what is left up to Windows 100%; a tap that raises counts as a like. A label in the corner says «Громче», «Это твой уровень», «Громче некуда» or «Музыка не играет»; Windows shows no volume flyout | nothing: the key only adds, and you lower with the Windows volume |
| Both together | show the player window; keep holding to assign new keys | |

Windows gives an ordinary program no keys while the active window belongs to a program started as administrator, so
the keys are silent there until you turn on **Клавиши поверх окон администратора** in the tray menu. Windows asks for
consent once; after that a small helper hands over the two player keys from such windows. Of the other keys it tells
only that one went down while a player key is held, never which
([ADR-0008](docs/adr/0008-keys-over-administrator-windows.md)). It covers keys that type nothing: Ctrl, Alt, Shift, F1-F24,
arrows, media keys. New keys can be assigned only over an ordinary window. The helper lies in Program Files: turn the
menu item off before you delete the player, and it is gone too.

Your level is set with the Windows volume, which is also the most the player plays: the player never moves it by
itself, only quietly lowers its own gain, and the volume key raises toward your level ([dev/volume-flow.md](dev/volume-flow.md)).

## Run it

Python 3.10+ and, for downloads, ffmpeg 5.0 or newer with ffprobe. On Windows the player finds the system one and
installs the latest stable release itself when there is none (`ffmpeg_tool.py`); elsewhere install it with your
package manager.

```
pip install -r requirements.txt
python -X utf8 -B music.py login        # sign in to YouTube Music (optional: guests get public sources)
python -X utf8 -B music.py player       # start the worker if needed and open the player window
```

`music.py worker` runs only the background worker; the player is then at <http://127.0.0.1:8791/>.
`desktop/windows/install-startup.ps1` starts the worker at Windows sign-in. A single Windows executable is described
in [desktop/windows/exe/README.md](desktop/windows/exe/README.md).

Sign-ins, the browser profile, the database, listening history and audio stay on your computer in `auth/`,
`browser/`, `cache/`, `state/` and `library/`, which git ignores.

## Tests

The tests run offline, with temporary state and mocked services. They are grouped by area in
[tests/](tests/README.md):

```
python -X utf8 -B -m unittest discover -s tests -t . -p "test_*.py"
node tests/page/test_player.cjs
```

The `Tests` workflow runs them on every pull request.

The window itself is tested in a real browser, without a worker or accounts: [tests/visual/](tests/visual/README.md)
compares pictures of its states with baselines and checks what it shows against the sound that is measured.

```
cd tests/visual && npm ci && npx playwright test
```

The `Visual` workflow runs them on every pull request and every three hours.

## Layout

| Path | What it is |
|---|---|
| `music.py` | the shared core: database, candidate pool, `verdict()`, taste; the command line |
| `worker.py`, `server.py` | the background loop and the local HTTP API on 127.0.0.1:8791 |
| `player_paths.py` | the player folder, the database path, the worker's lock file and port, for every module |
| `player.py`, `player.html`, `page_bus.py` | the queue, the page and the page's command channel |
| `ytsearch.py`, `spotify.py`, `sc.py`, `platforms/` | access to the platforms |
| `sources/`, `rules/` | where candidates come from and how they are judged |
| `track_media/` | for the track block: the track's music video and a live video, timed lyrics with a Russian translation, and Genius notes (`/api/track-media`); asks YouTube Music, LRCLIB, Genius and Google Translate |
| `local_audio.py`, `drive_audio.py`, `voice_audio.py`, `audio_features.py` | audio files, the Drive archive and listening models |
| `retention.py`, `diversity.py`, `feedback.py`, `misskip.py` | learning from listening |
| `desktop/` | everything OS-specific: keys, volume, window, autostart, the Windows exe |
| `volume/` | the volume module, the one owner of the Windows volume ([ADR-0009](docs/adr/0009-one-owner-of-the-windows-volume.md)): its rules `volume/flow.py` and its owner thread `volume/owner.py` |
| `dev/`, `docs/`, `experiments/` | specs, optional checks, decisions and experiments |

[docs/notes-2026.md](docs/notes-2026.md) keeps the dated working notes (in Russian) that explain earlier decisions.

## Contributing

Fork it, change it in your own words with a coding agent, and send one tested change back:
[CONTRIBUTING.md](CONTRIBUTING.md). Agents follow [AGENTS.md](AGENTS.md); the open work is in the issues.
