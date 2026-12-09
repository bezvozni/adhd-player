# Google Drive archive pilot

The listener reports 5 TB Google Drive capacity and explicitly requested an immediate bounded storage trial on November 30, 2026. This changes the earlier defer-only plan for a small pilot; it does not migrate the working SQLite database or local ready-audio reserve.

## Observed result

A dedicated Music That Works folder was created through the connected Google Drive tool. Independent metadata reads show shared=false and only an owner permission. A 250-byte synthetic JSON probe was uploaded, read back through the connector and compared byte-for-byte with its local original. Its SHA256 matched. No history, likes, database or credentials were in that probe. The folder link and receipts remain under ignored cache/drive-pilot/.

A copy of one locally verified complete audio file was prepared (4,730,683 bytes; 234.446 seconds). Its local copy matched the original/source-manifest SHA256. Automatic approval review rejected the real audio upload, stating that the listener's broad wish to try Drive did not specifically authorize sending that private/sensitive track to this destination. The action was not retried or routed around that rejection. An explicit file/destination permission question is pending in the chat. No real audio was uploaded at this checkpoint.

## Boundaries

The 5 TB total and remaining free quota have not been checked through an about/quota endpoint. These connector operations do not measure autonomous player access or PC-to-Drive throughput. Direct materialization of an authenticated raw-download link from the local Node environment failed; the small probe was verified using the bounded bytes already returned by the connector's default fetch, without requesting an inline full-audio payload. No large binary round-trip, byte-range playback, offline cache-miss latency, retries or resumable transfer has been tested.

This is a storage capability probe, not a production archive adapter or a new source of recommended music. Local originals remain intact. No sharing change, recurring task, subscription change, live-player restart, database move or bulk upload was made. The shared refusal-report implementation path is missing (ENOENT), so a separate shared refusal report could not be saved; the observable gate and unfulfilled scope are recorded here and on M37 without creating a parallel journal.

## Authorized audio upload and updated direction

After the initial review gate, the listener explicitly approved the exact selected recording and folder. The subsequent 4,730,683-byte audio/mp4 upload succeeded. Drive metadata independently confirmed expected size, parent folder and shared=false/owner-only permissions. Full audio readback/hash and player playback remain unverified. The earlier pending-permission paragraph is superseded by this result.

The listener then explicitly requested direct Drive playback with no persistent local audio storage, accepting RAM buffering. A clarification confirmed that only audio moves: preferences/history remain local. This supersedes the prior local-first audio design. The player still needs its own authenticated Drive adapter, Range serving, bounded RAM prebuffer, skip/seek tests and a safe migration boundary before local originals can be removed. Chat-connector access is not player OAuth access. No originals were deleted.

## Autonomous player connection, November 30, 2026

M40 now owns the explicitly prioritized Drive playback work; M30 has a continuation checkpoint and is Todo. The current native command path works through an elevated cmd.exe PTY. The default rclone configuration has no remotes, so connector access has not been mistaken for player authorization. The shared legacy catalog contains no reusable music/Drive adapter.

The new drive_audio.py connect command starts rclone OAuth without opening a browser. It keeps the response in process memory and writes the token only to ignored state/drive/rclone.conf. Existing configuration is never overwritten. A sanitized connection.json exposes only connection status and the temporary local authorization URL. OAuth uses rclone's Drive scope; the application remote points at the dedicated Music That Works folder. This folder setting is an application boundary, not a narrower Google OAuth permission. The user must review and approve Google's consent screen.

The first bounded reader verifies the remote file ID and size, then checks the full SHA256 before admitting bytes into an immutable RAM cache. No audio output path, mount or VFS disk cache is used. Cache capacity is 128 MiB, each admitted file is limited to 32 MiB, and one cold load runs at a time. Already buffered reads remain available during a slow prefetch. This is a cache budget, not a hard process-memory ceiling: active readers and transient allocations also use RAM. Credentials and the private manifest remain ignored.

Four focused synthetic tests pass: complete OAuth response/exclusive config creation; RAM reuse/eviction; oversize or mismatched content rejection; buffered access while a slow prefetch waits. These tests do not establish real Drive playback. The user authorization is pending. After it completes, run drive_audio.py verify --manifest cache/drive-pilot/stream-manifest.json and retain its size/hash/cold/warm measurement. Then integrate the verified remote registry into readiness and /api/audio with HTTP Range/seek checks before cutover. The live player is not yet switched; local originals remain untouched.

## Verified reads and actual deployment boundary

Player-owned OAuth completed. The exact approved recording was read into RAM and its full SHA256 matched. The isolated native HTTP check passed real beginning/middle/end ranges, a full hash, invalid Range 416 and recovery from an emptied RAM cache. The successful initial run used the rclone reader: initial load 3.469 s, observed range timers 125/0/16 ms and empty-cache recovery 3.266 s. Those timer values have platform clock resolution and are not physical audio latency.

The final reader uses direct Drive files.get by ID, checks the configured parent folder and canDownload, then size and full SHA256. Its admission to the real local registry succeeded for the single approved recording; cache/drive-pilot/runtime-registration.json confirms registration and preserved original. A SQLite backup was made before registration. Local readiness, prefetch, retention metadata and /api/audio now recognize registered cloud recordings. A cold registered recording is not advertised as ready and never falls back to local bytes.

94 combined tests passed at deployment. Additional focused tests for direct-API cooldown, OAuth renewal and atomic custom-client replacement pass; the current Drive suite has 10 tests. The existing worker was restarted only after zero-page and ownership checks. The prepared restart script timed out without a success receipt; later native process and API reads verified canonical pythonw ensure-worker PID 27012 and alive.pages=0. Latest real cloud requests on port 8791 returned 503. A direct Drive request separately confirmed 403 rateLimitExceeded for the shared rclone project quota. Thus reliable live cloud playback is NOT verified, despite successful bounded reads. No bulk migration or deletion happened.

Rclone's current documentation says the shared client is being retired during 2026 and requires an own client_id. The next required step is a Desktop app OAuth client from a listener-controlled Google Cloud project with Drive API enabled. The existing Drive-only grant does not authorize Cloud project/client management. The helper now supports connect --client-file with credentials in the child environment/private configuration and atomic replacement only after successful new consent. These latest helper changes are source-tested and can run independently; they have not been reloaded into the current worker. See dev/drive-connection.md. Keep M40 active and preserve the old login and originals until the new client and all cutover checks pass. The missing shared refusal-report implementation still prevents a separate shared report; the API quota is a technical failure, not a policy refusal.
