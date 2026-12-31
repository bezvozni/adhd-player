"""The module map: which module each production Python file belongs to, and which modules may import which (#335).

The owner approved the plan that splits the player into 14 modules on 2026-12-31 (#14). This file is its data, and
tests/repo/test_module_boundaries.py checks the repository against it:

  MODULES          the modules, one line each on what the module does
  HOME             every production Python file (tracked *.py outside tests/, dev/, experiments/, .github/) and the
                   module of its main job today
  MIXED            files that also hold parts of other modules, and which: where the split will cut
  ALLOWED          which modules each module may import: the design of the plan's "how the modules talk"
  KNOWN_CROSSINGS  imports between modules that exist today although ALLOWED forbids them: this list only shrinks
  UI_KNOWN_WORKER_PATHS  worker paths (/api/... and the worker's own pages, such as /video) that the UI blocks in
                   ui/*.js reference today: this list only shrinks
  KEYS_TO_SHELL_EVENTS  the named events the keys signal and the exe waits on: the one link that bypasses core

Imports are compared module by module, not file by file: a new import between two files of modules that may already
talk is fine. The 14 modules are the plan's; "tools" stands for the developer tools that are not part of the player.
Data only: the checks live in the test.
"""

MODULES = {
    "keys": "listens to the two keys (tap, hold, both together, reassignment) and sends commands; never sets the "
            "volume",
    "settings": "reads the settings files and hands out their values; each setting's meaning belongs to its module",
    "volume": "the Windows volume, the player's gain, the listener's level, inaudible fades, Windows back to 50%",
    "playback": "plays the current track (load, start, end, skip and its undo, pause), serves the audio bytes, "
                "reports what was heard",
    "queue": "which track comes next; rule H1 (a track shown in the queue will play); the reserve; guest mode",
    "algorithms": "ranks candidates and learns from listening; the selection rules (verdict)",
    "audio_analysis": "analyses sound: a track's opening, the share of voice, audio features, the strong moments",
    "integrations": "YouTube Music, Spotify, SoundCloud, TikTok, Google Drive and other outside services as APIs; "
                    "sign-ins; candidate sources; reports to the platforms",
    "audio_files": "downloads, checks, caches and keeps recordings: the disk, Drive, the archive",
    "data": "the SQLite database: schema, connections and the lock, writes to shared tables, the catalog, data scopes",
    "core": "the worker only: background job schedule, HTTP routes, the registry of open windows, paths and port, log",
    "interface": "only shows (timeline, track card, list, algorithm panel, volume scale, status line); decides and "
                 "sends nothing; no Python",
    "shell": "shell and updates: the exe window, frame, tray, autostart, starting and watching the worker, updating "
             "the code and the exe, the OS adapter in desktop/",
    "diagnostics": "collects the numbers for the ?dev panel and the tray (stats, track details, sign-ins, CPU and "
                   "memory); writes nothing",
    "tools": "not part of the player: developer tools; nothing in the player imports them",
}

HOME = {
    # keys
    "desktop/windows/hotkeys/keys.py": "keys",
    # volume
    "desktop/windows/volume.py": "volume",
    "volume/__init__.py": "volume",
    "volume/flow.py": "volume",
    "volume/owner.py": "volume",
    "volume_events.py": "volume",
    # queue
    "guest_catalog.py": "queue",
    "play_queue.py": "queue",
    "player.py": "queue",
    # algorithms
    "bet_forecast.py": "algorithms",
    "diversity.py": "algorithms",
    "jev_mood.py": "algorithms",
    "misskip.py": "algorithms",
    "retention.py": "algorithms",
    "rules/__init__.py": "algorithms",
    "rules/evidence.py": "algorithms",
    "rules/modernity.py": "algorithms",
    "rules/titles.py": "algorithms",
    "rules/vocal.py": "algorithms",
    "selection/__init__.py": "algorithms",
    "session_mood.py": "algorithms",
    # audio_analysis
    "audio_features.py": "audio_analysis",
    "highlights.py": "audio_analysis",
    "intro.py": "audio_analysis",
    "section_audio.py": "audio_analysis",
    "voice_audio.py": "audio_analysis",
    # integrations
    "accounts.py": "integrations",
    "catalog_sync.py": "integrations",
    "codex_planner.py": "integrations",
    "feedback.py": "integrations",
    "platform_scope.py": "integrations",
    "platforms/__init__.py": "integrations",
    "platforms/soundcloud.py": "integrations",
    "platforms/spotify.py": "integrations",
    "recording_identity.py": "integrations",
    "route_gateway.py": "integrations",
    "sc.py": "integrations",
    "sources/__init__.py": "integrations",
    "sources/common.py": "integrations",
    "sources/feeds.py": "integrations",
    "sources/foreign.py": "integrations",
    "sources/library.py": "integrations",
    "sources/new_releases.py": "integrations",
    "sources/platform_search.py": "integrations",
    "sources/public_youtube.py": "integrations",
    "sources/recommendations.py": "integrations",
    "sources/search_tracks.py": "integrations",
    "sources/seeds.py": "integrations",
    "sources/soundcloud_search.py": "integrations",
    "sources/spotify_search.py": "integrations",
    "sources/tiktok.py": "integrations",
    "sources/user_playlists.py": "integrations",
    "spotify.py": "integrations",
    "track_media/__init__.py": "integrations",   # videos, lyrics, translations, Genius notes from outside services
    "track_media/genius.py": "integrations",
    "track_media/http.py": "integrations",
    "track_media/lyrics.py": "integrations",
    "track_media/match.py": "integrations",
    "track_media/translate.py": "integrations",
    "track_media/videos.py": "integrations",
    "ytm.py": "integrations",
    "ytsearch.py": "integrations",
    # audio_files
    "audio_staging.py": "audio_files",
    "drive_audio.py": "audio_files",
    "ffmpeg_tool.py": "audio_files",
    "local_audio.py": "audio_files",
    "recommendation_archive.py": "audio_files",
    # data
    "catalog.py": "data",
    "data_scopes.py": "data",
    "music.py": "data",
    "source_graph.py": "data",
    # core
    "page_bus.py": "core",
    "player_paths.py": "core",   # the player folder, the database path, the worker's lock and port (#337)
    "server.py": "core",
    "worker.py": "core",
    "worklog.py": "core",
    # shell
    "desktop/__init__.py": "shell",
    "desktop/portable.py": "shell",
    "desktop/windows/__init__.py": "shell",
    "desktop/windows/runtime_packages.py": "shell",
    "updates.py": "shell",
    "updater/__init__.py": "shell",   # the update module (#330, ADR-0011); nothing imports it before the switch
    "updater/rules.py": "shell",
    "updater/source.py": "shell",
    "updater/stage.py": "shell",
    "updater/swap.py": "shell",
    "updater/boot.py": "shell",
    # diagnostics
    "resource_usage.py": "diagnostics",
    # start_timing.py (#287, #311) measures the silence before each track start and the worker's own answer times,
    # and turns the page's record into one log line that server.py writes. It decides, stores and owns nothing, and
    # no other module reads it: diagnostics, not playback, whose start it only watches.
    "start_timing.py": "diagnostics",
    # tools: the plan's appendix puts build.py under the shell; it builds the exe in CI and on a developer's PC and
    # never runs inside the player, so it is a tool here.
    "desktop/windows/exe/build.py": "tools",
    "jev_tasks.py": "tools",
    "project_board.py": "tools",
    "selection/bench.py": "tools",
}

# The other modules a file holds parts of, besides its HOME (the plan's appendix "files by module").
MIXED = {
    "catalog.py": ("integrations",),
    "catalog_sync.py": ("data",),
    "desktop/portable.py": ("keys", "volume"),
    "desktop/windows/__init__.py": ("keys", "volume"),
    "desktop/windows/hotkeys/keys.py": ("volume", "shell"),
    "drive_audio.py": ("playback", "integrations", "tools"),
    "guest_catalog.py": ("integrations", "data"),
    "intro.py": ("algorithms",),
    "jev_mood.py": ("integrations", "core"),
    "local_audio.py": ("playback", "queue", "integrations"),
    "music.py": ("algorithms", "integrations", "core"),
    "player.py": ("playback", "algorithms", "integrations", "data", "interface", "diagnostics", "tools"),
    "recommendation_archive.py": ("integrations", "data", "core", "tools"),
    "rules/evidence.py": ("audio_analysis", "integrations"),
    "server.py": ("volume", "playback", "queue", "integrations", "audio_files", "interface", "shell", "diagnostics"),
    "sources/__init__.py": ("algorithms", "core"),
    "sources/common.py": ("algorithms",),
    "sources/foreign.py": ("algorithms",),
    "sources/tiktok.py": ("algorithms", "audio_files"),
    "updates.py": ("core",),
    "voice_audio.py": ("algorithms", "integrations"),
    "volume_events.py": ("data", "core"),
    "worker.py": ("keys", "algorithms", "integrations", "data"),
}

# Who may import whom: the target design, from the plan's "how the modules talk". Imports inside one module are
# always fine. A link that the plan does not name in so many words says why it is here.
EVERYONE = {"data", "settings", "core"}   # everyone may use the database, the settings and core's helpers (log, paths)
PLAYER = set(MODULES) - {"tools"}            # nothing in the player imports the developer tools

ALLOWED = {
    # The keys send commands to core (skip, pause, louder, quieter), which hands them to the active window; they
    # never touch the Windows volume. Their one other link, showing the exe window while both keys are held, goes
    # through named events: KEYS_TO_SHELL_EVENTS.
    "keys": EVERYONE,
    # Settings read the files; the other modules ask them for values.
    "settings": EVERYONE,
    # Volume alone writes the Windows volume and tags each change it makes; it gives the window the gain and the data
    # for the scale through core's routes.
    "volume": EVERYONE,
    # Playback reports what was heard (start, listened, end, skip) to core, which records the play and the
    # algorithms' learning as one record. audio_files (confirmed by ADR-0010): the bytes playback serves are
    # recordings that audio_files keep.
    "playback": EVERYONE | {"audio_files"},
    # The queue asks the algorithms rank(candidates) and passes them observe(event); it tells audio_files what to
    # prepare, and audio_files answer when it is ready.
    "queue": EVERYONE | {"algorithms", "audio_files"},
    # The algorithms rank and learn; they start nothing. audio_analysis (confirmed by ADR-0010): the measures
    # audio_analysis owns (its tables intro_*, audio_features) are the evidence the ranking and the verdict read.
    "algorithms": EVERYONE | {"audio_analysis"},
    # audio_files (confirmed by ADR-0010): audio_analysis decodes the recordings that audio_files keep, with their
    # ffmpeg.
    "audio_analysis": EVERYONE | {"audio_files"},
    # Integrations talk to the outside services; the other modules call them, not the other way round.
    "integrations": EVERYONE,
    # Audio files ask the integrations to download a recording or to give a link to its sound; they answer the
    # queue's requests and never start the choice themselves.
    "audio_files": EVERYONE | {"integrations"},
    # The database creates its schema once per process; one function of data writes each shared table.
    "data": EVERYONE,
    # Core routes HTTP to every module's handler and schedules the background jobs, so it may import any module.
    "core": PLAYER,
    # The interface only shows state and sends nothing; it has no Python, so any Python import from it is a crossing.
    "interface": set(),
    # The shell starts the worker and brings it back when it falls; the tray menu takes its numbers from diagnostics.
    "shell": EVERYONE | {"diagnostics"},
    # Diagnostics reads from any module and writes nothing.
    "diagnostics": PLAYER,
    # Developer tools may import anything.
    "tools": set(MODULES),
}

# Imports between modules that exist today although ALLOWED forbids them (found on main in December 2026). This list
# only shrinks: when the split removes one, the test asks to delete it here; a new crossing is not added here, it is
# either routed through an allowed module or, if the owner agrees, made allowed in ALLOWED. The file-level imports
# behind each pair are in the failure message of tests/repo/test_module_boundaries.py when one changes.
KNOWN_CROSSINGS = {
    # Since #326 the volume key only asks the worker, but when the answer does not say the volume module owns the
    # Windows volume (an older worker, none listening, or an owner that cannot reach Windows), a hold still lowers
    # Windows itself (keys.py run() -> desktop/windows/volume.py). ADR-0009 keeps this fallback for a hold that no
    # owner takes (#285).
    ("keys", "volume"),
    # volume_events.py, and the volume owner's fallbacks for an older page's set and for a missing Endpoint
    # (volume/owner.py), read and set the Windows volume through the OS adapter (desktop/__init__.py), which holds
    # volume's part of desktop/windows/__init__.py.
    ("volume", "shell"),
    # The OS adapter's volume functions call the volume module's file (desktop/windows/__init__.py ->
    # desktop/windows/volume.py).
    ("shell", "volume"),
    # player.py records volume changes (volume_events.py) and gives updates.py the track boundary (updates.py), both
    # jobs of core in the plan; guest_catalog.py and player.py read openings and strong moments (intro.py,
    # highlights.py), which belong to the algorithms' ranking; player.py reports to the platforms and reads source
    # labels (feedback.py, sources/__init__.py, spotify.py, sc.py), which core does after a play.
    ("queue", "volume"),
    ("queue", "shell"),
    ("queue", "audio_analysis"),
    ("queue", "integrations"),
    # jev_mood.py reads the queue (play_queue.py), prepares audio (local_audio.py) and asks Codex
    # (codex_planner.py); rules/evidence.py asks YouTube Music (ytsearch.py) for its evidence.
    ("algorithms", "queue"),
    ("algorithms", "audio_files"),
    ("algorithms", "integrations"),
    # The sources run their candidates through the selection rules (sources/foreign.py, sources/search_tracks.py ->
    # rules/); codex_planner.py reads openings (intro.py); feedback.py, sources/foreign.py and sources/tiktok.py
    # reach into the audio files (local_audio.py, recommendation_archive.py, ffmpeg_tool.py).
    ("integrations", "algorithms"),
    ("integrations", "audio_analysis"),
    ("integrations", "audio_files"),
    # The audio files start the queue's choice and read the queue (local_audio.py -> player.py, play_queue.py;
    # drive_audio.py -> play_queue.py): the plan's audio files <-> queue loop. local_audio.py and
    # recommendation_archive.py also run the analysis (audio_features.py, intro.py) and a selection rule
    # (rules/titles.py).
    ("audio_files", "queue"),
    ("audio_files", "audio_analysis"),
    ("audio_files", "algorithms"),
    # music.py holds the verdict (rules/), the YouTube Music session (ytm.py), the source steps of its command line
    # (sources/) and the voice tagger (voice_audio.py): the algorithms', integrations' and audio analysis' parts of
    # music.py (MIXED).
    ("data", "algorithms"),
    ("data", "integrations"),
    ("data", "audio_analysis"),
    # The OS adapter (desktop/__init__.py) that the rest of the worker asks for desktop services by its own contract:
    # process flags (music.py, voice_audio.py, ffmpeg_tool.py), file locks (audio_staging.py), installed programs
    # (ffmpeg_tool.py), the sign-in browser (spotify.py, ytm.py). Whether it becomes a service that every module may
    # use, or each call moves into its owner, is decided at stage 7 (shell and updates), ADR-0010; until then these
    # stay listed, since adding "shell" to those ALLOWED rows would also allow imports of updates.py.
    ("data", "shell"),
    ("audio_analysis", "shell"),
    ("audio_files", "shell"),
    ("integrations", "shell"),
}

# Worker paths that the UI blocks reference today: /api/... paths, and the worker's own pages (the routes server.py
# serves, other than the page itself at /). UI blocks only show state and send nothing; they get their data from the
# page through BLOCK_HOSTS in player.html (ui/README.md). Each entry below is a block that reads the worker itself
# (host.api), sends to it (the Drive sign-in and the ffmpeg choice, which the plan takes out of the window) or loads a
# worker page itself (track-screens.js frames /video, the worker's page that holds YouTube's player). This list only
# shrinks.
UI_KNOWN_WORKER_PATHS = {
    "ui/algo-panel.js": {"/api/stats"},
    "ui/track-screens.js": {"/api/track-media", "/video"},
    "ui/usage-rows.js": {"/api/drive-login", "/api/ffmpeg", "/api/jev-usage", "/api/resources"},
}

# Holding both keys shows the exe window for a look and then puts it back: keys.py signals these named events and the
# exe (Shell.cs) waits on them. It is the one link from the keys that does not go through core; the plan keeps it.
KEYS_TO_SHELL_EVENTS = {"Local\\ADHDPlayerPeek", "Local\\ADHDPlayerUnpeek"}
