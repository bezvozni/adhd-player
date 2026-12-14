# ADR-0002: The exe carries no ffmpeg; the player finds or installs one

- **Status:** Accepted
- **Date:** 2026-12-14
- **Decided by:** the owner, issue #63

## Context

The Windows exe was 111 MB; a classic desktop player is 40-50 MB. Measured on main: `ffmpeg.exe` and `ffprobe.exe`
were 59.6 MB of it (two static 83 MB programs), rclone 22.1 MB, the Python packages 16.4 MB, the embedded Python
about 11 MB, the player's own code 0.5 MB.

The player is not tied to an ffmpeg version. It decodes audio to mono PCM through a pipe, asks ffprobe for the
duration and format, and lets yt-dlp repair containers. Every ffmpeg since 5.0 does that, and many listeners already
have one.

## Decision

- The exe payload never contains ffmpeg. The exe stays under the size budget checked in CI (55 MB now; the budget
  goes down as rclone and the Python runtime leave the payload).
- Every caller asks `ffmpeg_tool.ffmpeg()` / `ffmpeg_tool.ffprobe()`. No other module builds the path of an ffmpeg.
- Lookup order: a copy in the player's own tools folder (`MUSIC_TOOLS/ffmpeg/bin`), then the system ffmpeg.
- No ffmpeg at all: the player installs the latest stable one without a question, through the system's package
  manager (winget), and as a separate copy in its own folder when that is missing or fails. The copy comes from the
  release builds that ffmpeg.org links to and is checked against its published SHA-256.
- A system ffmpeg that does not fit (older than 5.0, no ffprobe, no https) keeps being used and the listener is
  asked: update the system one, put a separate copy into the player's folder, or leave it. The player never changes
  an ffmpeg the listener installed without that answer.

## Alternatives

- Keep ffmpeg in the exe: no network needed on first launch, but more than half of the download for a program
  many PCs already have.
- A smaller "shared" build in the exe (small programs plus shared libraries): about half the size, still tens of MB,
  and still a second copy on a PC that has ffmpeg.
- Always download a separate copy and ignore the system one: simpler, but a 100 MB download for a listener who
  already has a current ffmpeg.
- Decode in Python packages instead of ffmpeg: yt-dlp needs ffmpeg anyway.

## Consequences

- **Pros:** the exe is 60 MB smaller; a listener's current ffmpeg is reused; the copy the player installs is the
  latest stable release, not the one pinned on build day.
- **Costs:** a PC without ffmpeg needs the internet on first launch before new tracks can be fetched, and until the
  installation ends downloads fail as with any missing program; the versions in use differ between PCs, so the
  floor (5.0) is what the code may rely on.

## Verification

- `tests/desktop/test_ffmpeg_tool.py` — lookup order, the silent installation when there is none, the question when
  the system one does not fit and that nothing is changed before the answer, the SHA-256 check of the download, and
  that no other module builds an ffmpeg path.
- `tests/desktop/test_windows_exe.py` — the build script downloads no ffmpeg and CI holds the size budget.
- `tests/page/test_player.cjs` — the status row asks and sends the answer.
- `.github/workflows/windows-exe.yml` — the unpacked exe has no ffmpeg, the exe is under the budget, and when the
  install code changes a real installation runs on the Windows runner.
