# Recommendation preparation and active listening

This is a local implementation draft for M30, with source coverage in M24 and complete-file supply in M20/M29. It has not been deployed by this session. The existing live worker was preserved because this tool environment cannot reach its loopback API or Windows Task Scheduler, and the unsandboxed command launcher fails before execution.

## Behavior

The canonical worker starts source collection independently of style-model warmup. An existing live page heartbeat automatically pauses new bulk source steps, account resource refreshes, paginated account requests, idle maintenance and bulk sound-index files. These resume after page heartbeats expire (the existing alive window is 40 seconds). No manual mode setting is required. Already running provider/library operations and a currently decoding file are not forcibly interrupted; this is cooperative yielding between units, not instantaneous process preemption. The current style-model DLL import is also not cancellable here. A full account SDK method can internally fetch several pages before returning; finer cancellation remains unimplemented.

Ready-audio serving, reaction processing, queue selection, the existing bounded local-file refill and active Jev work stay separate. The current reserve policy is reused; no 250 GB reservation, unlimited download or new visible browser is introduced. Downloaded complete files already pass duration/completeness checks and acoustic opening/transition extraction. Bulk reindexing resumes in idle preparation. This change does not add CLAP to live ranking, prove better music, or implement a broader hypothesis-reflection engine.

YouTube home now reads a bounded 20-shelf response and alternates songs with playlists on mixed shelves. Playlist pages contain up to 100 candidates, admitted in persistent chunks of eight rather than repeating only their first eight tracks. Spotify native seed-based recommendations are probed separately from saved tracks, playlists, artist catalog and search. Actual 401/403/404/429 responses enter the existing cooldown path; authorization is not proof of access. SoundCloud related/playlist and TikTok jobs reuse their existing adapters. No successful live recommendation request is claimed by this draft.

## Recording identity

The actual download path preserves direct YouTube recording IDs. Cross-provider lookup now requires equal full title/version, all credited artists, and compatible known duration (within two seconds or one percent), or matching valid ISRC when a duration is missing. Conflicting valid ISRCs reject even otherwise matching metadata. Raw catalog observations can supply missing original-provider duration/ISRC; counterpart facts are not borrowed to manufacture agreement. Checked YouTube facts are retained for subsequent lookups. The downloaded YouTube extractor ID must also equal the requested video ID before the file can be admitted.

These are conservative metadata checks, not acoustic fingerprints or proof that two providers deliver identical mastering. Missing/conflicting evidence leaves an unresolved track and the existing unavailable/error reason. Alias reconciliation, cross-provider audio fingerprint verification and a systematic unresolved-recording investigation are not implemented. Previously prepared files are preserved; their historical match evidence is not retroactively certified.

## Verification

Baseline: 19 source/feed tests passed; 36 local-audio tests passed. Three new source-worker tests exposed the missing independent collector/startup order before implementation. Final focused run: 79 tests covering preparation gates, source worker, source rotation, provider envelopes, catalog, identity and complete audio. An additional 13 intro tests and three further per-track preparation-boundary regressions passed (95 distinct checks total). Source syntax and Git whitespace checks passed. Updated older success fixtures now include duration evidence and matching full credits; disagreement tests retain rejection expectations. No listener acceptance or real download receipt exists for these changes yet.

## Applying the prepared change

The listener explicitly said the player is closed and a restart is allowed. Run the prepared local PowerShell script only while the page remains closed:

~~~powershell
& '<workspace>\executive-prosthetics\music\cache\apply-preparation.ps1'
~~~

It checks the existing task's canonical arguments and the zero-page API, verifies the owning process, backs up SQLite, rechecks page/process identity, stops only that worker and starts the same task. It preserves hotkeys and never opens a browser. It writes cache/preparation-deployment.json after a different worker answers. This script has been prepared and reviewed, not executed or validated natively in this environment. A restart receipt alone still does not establish successful feed collection or downloaded audio; inspect subsequent source_stats/feed_state/local_audio receipts before claiming that result.

## Idle-reserve follow-up, November 30, 2026

A read-only observation around 17:03 UTC found 125 ready files, 114 retained. After actual served/completed/unheard exclusions there were nine available drafts, seven primary drafts. No ready-file update had occurred since November 29. The existing eight-file warm minimum was already met, so old idle maintenance correctly declined more downloads under its previous policy. The initial hypothesis that retained-library files caused this particular stall was not supported: excluded library files were not in the available nine.

Idle preparation now targets the existing READY_RESERVE constant (24) while active listening retains its adaptive minimum/burst policy. Separate draft availability excludes retained and blocked files, so a library cannot hide a future shortage. Queue admission and committed identities are preserved. A full fresh reserve stops admission of more downloads. Two new regressions failed before this change (nine drafts failed to trigger idle preparation; retained files masked a hypothetical battle shortage); the full-reserve control already passed.

Actual source receipts showed Spotify 429 cooldowns and SoundCloud 401 cooldowns. YouTube Home's old connection-error pause had expired, yet other jobs continued while Home's last step remained November 29. The scheduler now revisits the oldest available feed after 15 minutes without a recorded attempt, without overriding active provider cooldowns or promising a hard deadline during an in-flight operation. The deadline/cooldown regression failed before the change and passed at 899/900-second boundaries afterward.

Verification: 89 queue/audio/preparation checks passed in 179.846 seconds; 12 source-choice/draft-availability checks passed in 0.798 seconds. Git whitespace checks passed. These are local tests, not new audio or a verified live recommendation request. Deployment receipt is still absent.

Correction: an earlier substring process filter matched its own diagnostic Python code argument. The reported PID 21724 was not a verified worker. Exact music.py script-argument matching found no canonical process visible in this tool session; host absence cannot be inferred. No process was stopped. The prepared deployment script independently verifies the real listening-port owner and never uses that PID. Remote correction: M30 record 20b99310-926b-4ba4-b6a2-6e0812c25cd4.
