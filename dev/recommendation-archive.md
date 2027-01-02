# Continuous recommendation archive

The active goal is fresh recommendations, not migration of the previous audio
collection. The listener explicitly superseded the old-copy plan on December 1,
2026. That owned copy process stopped after 93 verified entries. Its existing
copies remain unused; no cleanup was performed. The previous local preferences,
listening history and likes remain intact.

## Running path

The canonical `music.py ensure-worker` Windows task starts the local player and
`recommendation_archive.maintain`. This is ordinary application software, not a
Codex automation or an LLM loop. It keeps working after the coding chat closes.
The same worker lock and existing task recovery remain in force.

Two owned threads separate metadata collection from audio work. The authenticated
YouTube Music client reads Home shelves, their mixes, playlists, albums and artist
suggestions. Home refreshes every 15 minutes; visited sources refresh after six
hours. Normal playlists use available SDK pagination; dynamically generated mixes
request up to 1,000 current entries per visit and are revisited. This does not claim
to enumerate all of YouTube Music or every possible mood-generated recommendation.

Acquisition does not discard recommendations because of the old playback rules.
Selection retains its existing independent filters and taste/mood logic. Album
years come from release evidence. Uploader names are not promoted to artist credits.
Unknowns retain technical names until useful credits become available.

**Since 2027-01-02 (#624) audio comes directly.** `audio_download.py` is the one place
the archive gets audio from. Its default path is `yt-dlp` over the PC's own connection,
with no account cookies, because the route service described below gave no lease from
2026-12-08 on and the archive stayed without a new recording for 25 days (#427). The
direct path runs at most `DIRECT_AT_ONCE` downloads at a time with `DIRECT_GAP_S`
between starts; after YouTube asks to confirm "not a bot" or reports a rate limit, no
direct download starts for `BOT_PAUSE_S` (doubling to `BOT_PAUSE_MAX_S`, back after a
success), and no queued row is taken meanwhile. The route service is used only when
`download_paths` in `state/recommendations/settings.json` names it, for example
`["route", "direct"]`; a route that gives no lease then falls through to the direct
path. The rest of this section describes the route path and its history.

For audio, Music's `route_gateway.RouteClient` uses Request Gateway's documented
standalone route HTTP API (D-131). The default is `http://127.0.0.1:18889`;
ignored `state/recommendations/settings.json` may set `route_api_url`. No provider
source tree, filesystem path or Python import is required. This is the route
interface of the gateway stack, distinct from the site session/page API on 18890.
The latter has no documented YouTube policy and is not used for audio acquisition.
No code or configuration of the shared provider was changed.

Each download owns a pinned lease for YouTube/media domains. `yt-dlp` receives
its proxy through an in-memory option. No account cookies, proxy credentials or
CAPTCHA solver are passed into storage, logs or source control. Until #624 a missing
route did not permit direct fallback. The session context releases its own lease.
Unknown acquisition outcomes preserve request_id for recovery instead of blindly
creating a replacement request. An existing unresolved ID also survives a worker
restart followed by gateway downtime. A lost release reply preserves ownership.
Definite failures are deferred and rotate behind untouched recommendations so
age-restricted/deleted recordings cannot monopolize acquisition. Anonymous download
failures do not authorize exporting account cookies to the downloader.

The complete downloaded audio is duration/ID checked, analyzed with the existing
intro/signature pipeline, uploaded into the private Music That Works Drive folder,
read back and checked by full SHA256 before readiness. Google Drive uses its own
OAuth connection, separately from both the YouTube account and the download lease.
Temporary staging files, including failed partial downloads, belong to a temporary
directory under cache/audio and are removed on normal completion/failure. The
current source uses audio_staging to mark each owned directory and hold an OS file
lock throughout download, analysis and upload. Before a new job, cleanup removes
only marked directories whose owner lock has been released, including by a hard
process exit. Active jobs, incomplete markers, unmarked historical folders and
redirected paths remain untouched. The new cleanup requires a controlled worker
restart before it is active in production. That restart completed on December 2
at pages=0 (worker PID 19684), together with the verified RAM-ready queue snapshot
fix and sampler repair. The running server passed a registered recommendation's
Range response and full SHA256 after restart. Playback reads verified RAM buffers
through `/api/audio`.

Opening a player page stops admitting new preparation work. An in-flight provider
method or download may finish before the next boundary; internal SDK pagination
is not interruptible from this layer. Prebuffering needed for playback remains active.

## Local data and file identity

The canonical `cache/music.sqlite` stays on the PC. New tables describe actual
operational work, not a local Kanban mirror:

- `recommendation_frontier`: concrete source identity, metadata, freshness and errors.
- `recommendation_source_edges`: all observed parent/child source relationships.
- `recommendation_seen`: source, track, retrieval time and position, including repeats.
- `recommendation_audio`: deduplicated work state, retry time and route request recovery.
- Existing catalog entities, observations and relations retain provider metadata,
  recording/artist/release IDs and field provenance.
- Existing intro signatures/highlights retain measured audio features when analysis succeeds.
- `drive_audio` maps recording ID to Drive file ID, name, exact size, SHA256,
  measured duration and verification time.

Provider credits produce `Artist — Title.ext` labels. Filenames do not establish
identity. Equal bytes may share one file across different catalog IDs; multiple
recommendation occurrences and source edges remain separate. The audio codec and
bytes are not modified to embed labels. Missing attributes remain unknown.

Activation requires at least two fully archived recommendations. It demotes the
superseded ready-audio rows to `legacy`, drops their unplayed queue commitments
while no page is open, and enables Drive as the playback backend. It does not delete
the old originals or preferences. In this backend, selection only prebuffers;
the old direct download queue no longer acquires audio. New files enter the normal
pool with explicit column names, preserving extended installations such as src_pl.

## Verified native result, December 1

The own Desktop OAuth client was imported from the listener's download and its
redirect/config matched internally. The approved initial file passed the real
server's 206 Range and full SHA256 checks. A Route Provider probe then downloaded
a real Home recommendation: 3,477,052 bytes, 215.101 seconds, 5.085 seconds elapsed,
without account cookies or direct fallback, releasing its lease.

The first complete recommendation-to-Drive pass archived 3,288,966 bytes with its
source evidence and human filename. The canonical task was then restarted while
pages=0. After correcting the real pool schema mismatch, worker PID 28428 continued
creating cloud files independently: seven archived recommendations were observed
at activation, with more than 7,000 queued candidates. These are different counts;
queued metadata is not downloaded audio. Receipts are private under
state/recommendations/. A newly auto-archived file then passed the actual server's
Range check and full hash without sending playback/history events or making sound.

The connected Drive reported total=5,497,558,138,880 bytes. Audio belongs in the
configured dedicated folder; every admitted cloud recording verifies that parent.
No files are placed in Drive root. No new provider, system VPN, paid CAPTCHA,
sharing setting or subscription was started or changed.

## Limits and next checks

The current full-buffer reader caps a single file at 32 MiB and its RAM cache at
128 MiB, excluding active readers and transient allocations. It is not a hard RSS
limit. Unavailable videos/routes are retried; not every recommendation is guaranteed
downloadable. The archive passes its 32 MiB budget to yt-dlp: known oversized
files stop before transfer, progress hooks stop unknown-length transfers after the
budget is exceeded, and the completed file is checked again before analysis.
Transfers can briefly exceed the budget by a downloader chunk; this is not a hard
process-memory cap. Oversized recommendations retain their metadata and retry
state. Supporting complete long-file playback needs a different buffering design.

Google External OAuth applications left in Testing issue seven-day refresh tokens
for Drive scopes. Verify/finish the listener-controlled publication configuration
and reauthorize as needed before promising unattended access beyond that period.
Do not publish the app automatically. See
[Google token expiration](https://developers.google.com/identity/protocols/oauth2#expiration).

Regression checks:

```powershell
python -B -m unittest tests.sources.test_route_gateway tests.sources.test_recommendation_archive tests.sources.test_catalog tests.audio.test_drive_audio tests.audio.test_local_audio tests.queue.test_play_queue tests.sources.test_source_worker
```

Native receipts prove HTTP/media bytes, not physical speaker output or the quality
of taste/mood adaptation. Existing resource_usage ppid errors remain on M31; they
were not changed as part of the archive work.

## Provider relocation observed during OAuth follow-up

A later read found the configured old session_provider SDK directory empty and the prior localhost:18889 API refusing connections. The provider owner has moved it under <gateway project>/session_provider/route_provider. Its current README directs consumers to the request_gateway local HTTP API on 18890, lists only other sites, and does not document a YouTube/raw-media route contract there. Do not restore old aliases, import the new provider internals, restart that owner's service, turn off maintenance or silently use a direct download. Metadata discovery can continue; new audio must wait for an available supported route interface.

This dated blocker was superseded on December 2 by the public D-131 route
contract at `<gateway project>/README.md`. Both HTTP services were
live: 18890 health returned ok, and the 18889 route snapshot reported 172 healthy
routes and 160 available. Music now consumes only HTTP. The first real attempts
obtained routes but encountered unavailable/age-restricted YouTube videos; they
did not use account cookies. A regression reproduced repeated selection of an
unavailable recording ahead of untouched candidates. Rotating failed attempts
fixed it. The seven focused suites passed 137 tests, including real loopback HTTP
lease lifecycle, uncertain acquisition, release and restart recovery. These tests
alone do not prove a new successful production download or autonomous growth.

A further real fresh candidate transferred audio but took 146.875 seconds before
the existing Drive archive size/duration guard rejected it. Complete-download
duration validation had passed: it exceeded the 32 MiB file cap. The archive now
supplies an early downloader byte budget, checks unknown-length progress and
rejects any oversized completed file before decoding. Two new checks first failed
without the budget; all 140 focused checks then passed. Worker PID 27040 loaded
this change at pages=0 through the existing Windows task. Private receipts remain
under `cache/gateway-deployment.json` and `state/recommendations/`; framework and
source publication work remain separate from this runtime change.

The deployed HTTP consumer then demonstrated autonomous archive growth from 40 to
44 recordings. One newly archived recording, `The Score — Legend.webm`, passed the
actual running player's HTTP 206 Range response and full SHA256 check (2,934,912
bytes). Its initial cold Range request took 1,891 ms; this is not skip latency or
physical sound verification. Receipt: `state/recommendations/gateway-playback-check.json`.
The final byte-budget update runs in PID 27040; the successful recording above was
created by the preceding HTTP-enabled worker, before that final controlled restart.

An automatic approval review rejected the first combined diagnostic because maintenance() was interpreted as a mutating operation. No rejected command was run. A separate explicit GET /v1/status check was accepted, then failed technically with connection refused. No maintenance state or provider setting was changed. The shared refusal-report implementation remains absent, so its separate report could not be saved; these facts are retained in the existing project runbook and M40.

## Continuous RAM-only parallel archiving — December 2

Per listener instruction (never stop the download; speed up the export), recommendation audio archiving now runs continuously even while a player page is open (`pages > 0`), while metadata collection (`collect_loop`) continues yielding to active listening.

- **RAM-only pipeline:** `local_audio.download_bytes` fetches direct HTTPS audio streams in 4 MiB Range chunks into RAM (through the pinned Request Gateway proxy until #624; directly since then), enforcing the 32 MiB byte cap, `intro.analyze_bytes_with_duration` runs a single-pass `ffmpeg pipe:0` decode for both duration verification and intro/highlight extraction (eliminating per-track `ffprobe` spawns, with `audio_staging` fallback only for non-streamable containers), and `drive_audio.upload_bytes` / `archive_bytes` performs direct Google Drive HTTP v3 multipart uploads with thread-local HTTPS keep-alive (`www.googleapis.com`), setting the target folder and final readable name in one request and cryptographically verifying Google Drive's server-computed `sha256Checksum`, `size`, `parents`, and `capabilities.canDownload` without spawning `rclone.exe` or reading files back into the playback RAM cache.
- **Non-blocking Drive concurrency:** `drive_audio` no longer serializes network calls under a global mutex; `_requests` guards only shared exponential rate-limit backoff (`_retry_after` / `_rate_limit_streak`), so active playback reads (`remote_bytes`) never block behind background archive uploads.
- **AIMD adaptive concurrency (`AdaptiveController`, the values of December 2; the current ones are in the next section):** `recommendation_archive.maintain` scales active archive workers dynamically between `MIN_ARCHIVE_WORKERS = 2` and `MAX_ARCHIVE_WORKERS = 32` (initial `16`), bounded by a `192 MiB` in-flight RAM byte budget, free system RAM thresholds (`800 MiB` grow / `600 MiB` shrink), a `0.36 s` upload pacer (keeping upload rate under Drive's `files.create` cap), and a 4-slot `ffmpeg` decode semaphore (`_DECODE_SEM`). Congestion signals (`drive_rate_limited`, `RouteUnavailable`, `RouteAcquisitionUnknown`, `low_ram`) shrink target concurrency multiplicatively with cooldown.
- **Verification:** Full gate passed **311/311** Python tests plus `node test_player.cjs`. Live worker PID `3456` demonstrated sustained autonomous RAM-only archiving at **~1,500–1,750 tracks/hour** (**502 tracks / 2.34 GB in 20 minutes**, **146 tracks / 665.5 MB in 5 minutes**, **1,198+ total Drive recordings**), zero Drive rate-limit errors, zero new files in `cache/audio`, CPU ~16%, and verified `/api/audio` 206 Range + full SHA256 playback reads.

## Current concurrency values — December 29

The December 2 entry above keeps the values of that day. The code has raised them since. These are the lines in
`recommendation_archive.py` now; `tests/repo/test_docs_match_code.py` fails when one of them differs:

```
MIN_ARCHIVE_WORKERS = 4
DEFAULT_ARCHIVE_WORKERS = 24
MAX_ARCHIVE_WORKERS = 48
DEFAULT_INFLIGHT_BUDGET = 256 * 1024 * 1024
MIN_FREE_RAM_GROW = 800 * 1024 * 1024
MIN_FREE_RAM_SHRINK = 600 * 1024 * 1024
UPLOAD_MIN_INTERVAL = 0.25
_DECODE_SEM = threading.Semaphore(6)
```

So by default the archive starts with 24 workers and scales between 4 and 48 (`archive_workers` and
`max_archive_workers` in `state/recommendations/settings.json` move them within that range), with a 256 MiB
in-flight budget; it starts at most one upload every 0.25 s and decodes at most 6 files at once. `dev/SPEC.md` 7.3
gives the same range.
