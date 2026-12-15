# ADR-0003: The Google Drive sign-in is the player's own code; no rclone

- **Status:** Accepted
- **Date:** 2026-12-14
- **Decided by:** the owner, issue #64

## Context

After ADR-0002 the exe was 51 MB, and 22 MB of that was `rclone.exe`. Since the recordings are read from and
uploaded to Drive directly over HTTPS, rclone did one thing for the player: it opened Google's consent page and
renewed the access token. The player started a whole program for two HTTPS requests.

## Decision

- The exe payload contains no rclone and no module starts one. `drive_audio.py` starts no program at all.
- The sign-in is Google's flow for an installed application, written with the standard library: consent in the
  browser, the answer on a one-time address `http://127.0.0.1:<port>/` of this PC, PKCE (S256) and a `state` value
  that every request to that address must carry. The token is exchanged and renewed at
  `https://oauth2.googleapis.com/token`.
- The login stays where it was, in `state/drive/rclone.conf`, with the same keys in the format rclone wrote. A
  player that signed in through rclone keeps its login and needs no new sign-in.
- The player signs in only with an OAuth client it was given: the one saved in the login, or
  `state/drive/oauth-client.json`. It never borrows rclone's shared client. A login that rclone made with its shared
  client asks for a new sign-in once its access token ends, and the player says that the client file is missing
  instead of opening a consent that cannot start.
- The client secret, the tokens and Google's answers never reach stdout, a log, an exception text or the status
  file. A refused renewal is "login expired"; a network failure is not.
- The CI size budget of the exe is 32 MB.

## Alternatives

- Keep rclone in the exe: 22 MB for a sign-in.
- Download rclone on first use, like ffmpeg: still a second program to fetch, to keep current and to trust, for two
  HTTPS requests.
- Google's Python client libraries: more packages in the payload for what about 150 lines of standard library do.
- The device-code flow, which needs no local address: Google limits it to the `drive.file` and `drive.appdata`
  scopes, and the saved logins use the full Drive scope.

## Consequences

- **Pros:** the exe is 22 MB smaller (about 29 MB); one program fewer to keep current; renewing the token is one
  HTTPS request instead of a program start; an expired login and a lost connection are told apart.
- **Costs:** the sign-in code is ours to keep working when Google changes its endpoints; a first sign-in needs the
  OAuth client file (`dev/drive-connection.md`), because rclone's shared client is no longer a fallback; an older
  exe's `player\runtime\tools\rclone` stays on disk unused until the listener deletes it.

## Verification

- `tests/audio/test_drive_audio.py` — the token is renewed at Google's endpoint and the rest of the login stays; a
  refused renewal counts as an expired login and a network failure does not; a login without its own client sends
  nothing and asks for a sign-in; the consent runs on a local address with PKCE and ignores requests without the
  right `state`; the first sign-in, the second one and the missing client file; `drive_audio.py` starts no program.
- `tests/desktop/test_windows_exe.py` — the build script downloads no rclone and CI holds the size budget.
- `tests/page/test_player.cjs` — the Drive row says when the client file is missing.
- `.github/workflows/windows-exe.yml` — the unpacked exe has no tools folder and the exe is under the budget.
