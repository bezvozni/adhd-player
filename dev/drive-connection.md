# Player-owned Google Drive connection

The player uses its own OAuth credentials. The chat's Google Drive connector is
not an application credential provider. Keep `state/drive/` private and ignored.
Never paste tokens or client JSON into an issue, commit, prompt or screenshot.

## Own OAuth client

The shared rclone client returned real `403 rateLimitExceeded` responses during
the November 30 pilot. Its quota is shared with other rclone users. Rclone also
documents retirement of this shared client during 2026. Do not use successful
occasional downloads as evidence of a reliable production connection.

In a Google Cloud project controlled by the listener:

1. Enable Google Drive API.
2. Configure the OAuth consent screen for Music That Works. For a personal
   External testing app, add the listener as a test user. Request the Drive
   scope needed to read and write the chosen existing folder.
3. Create an OAuth client with application type **Desktop app**.
4. Download its JSON directly to `state/drive/oauth-client.json` in this checkout.
   Do not send this file through the chat. Do not add billing, deploy resources
   or publish an app as part of this connection step.

Official references: [Google OAuth setup](https://developers.google.com/workspace/guides/create-credentials)
and [OAuth for installed applications](https://developers.google.com/identity/protocols/oauth2/native-app).
Verify the consent/testing configuration and actual token lifetime before
promising unattended long-term access. A fresh login alone does not prove renewal.

From the music directory:

```powershell
python -X utf8 -B drive_audio.py connect --client-file state/drive/oauth-client.json
```

An initial installation also needs `--folder-id` for an existing private folder.
The current pilot already has its folder setting. Read Google's consent URL with
`python -B drive_audio.py status`, open it manually and complete consent.
The command does not open or control any browser. It remains running until consent
completes or its ten-minute timeout expires. With the client JSON saved as
`state/drive/oauth-client.json`, the player's own sign-in (the tray menu, the red
row in the page) does the same and opens the consent page itself.

The sign-in is the player's own code since ADR-0003; no rclone is started. Google
answers the consent on a one-time address `http://127.0.0.1:<port>/` that exists
only while the sign-in waits; the request carries PKCE and a `state` value. The
client secret and the tokens go only to Google's token endpoint and into the
private login file, never to a command line, a log or the status file. The login
file keeps its name and format (`state/drive/rclone.conf`), so a login that rclone
made with the listener's own client keeps working. A new token replaces the
previous configuration atomically and only when it is complete. Failed or
cancelled consent preserves the previous login. The full Drive OAuth scope is
broader than the selected folder; the folder check is an application restriction,
not a Google permission boundary.

## Playback and verification

`drive_audio.py` reads registered recordings by immutable Drive file ID using
`files.get`. Before cache admission it checks parent folder, download capability,
size and full SHA256. The player renews its own token at Google's token endpoint
with the client saved in the login; it does not embed or borrow rclone's OAuth
client and does not reuse chat connector credentials.

The RAM cache admits at most 128 MiB and rejects tracks larger than 32 MiB. Active
HTTP readers and transient allocations also consume RAM; this is not a hard
process memory limit. One loader runs at a time. A bounded prefetch queue serves
selection without blocking its thread, and buffered reads do not take the loader
lock. A quota failure produces a cooldown rather than immediate repeated requests.

The existing `/api/audio?v=...` serves registered cloud audio from verified RAM
with byte ranges and `Cache-Control: no-store`. Registered recordings never fall
back to disk. Readiness requires the RAM buffer; a cloud catalog entry alone does
not mean instant playback. Retention is local metadata and preserves rollback
originals. Browser-managed cache behavior and physical sound require a separate
listener/browser check; server cache headers are not a disk-forensics proof.

Focused checks:

```powershell
python -B -m unittest tests.audio.test_drive_audio tests.audio.test_local_audio tests.queue.test_play_queue
python -B drive_audio.py verify --manifest cache/drive-pilot/stream-manifest.json
python -B dev/check_drive_playback.py --manifest cache/drive-pilot/stream-manifest.json
```

The manifest is private and bound to the exact approved recording. The native
HTTP check runs its own loopback server and temporary SQLite registry. It sends
no listening, queue, rating or history events and makes no sound. No audio file
is written. Its empty-RAM check emulates lost process memory; it is not a full
Windows reboot proof.

## Migration boundary

M40 remains unfinished. Only one explicitly approved pilot recording is currently
registered in the real database. Other audio still uses the existing local path.
This is a staged migration, not the final architecture. The remaining cohort,
new-download cloud writer, full queue/rapid-skip behavior and whole-process restart
must pass with a reliable private client before cutover or removal of originals.
Do not delete local audio or describe all storage as cloud-backed at this stage.

## Active recommendation collector

The old-audio migration plan was superseded by the listener. See [recommendation-archive.md](recommendation-archive.md) for the deployed continuous recommendation-to-Drive pipeline and its local database. Own OAuth now works and live source/audio checks passed; the earlier shared-client blocker is historical. The old originals are retained but no longer eligible after recommendation activation.
