"""Where the player lives: its folder, the database, the worker's lock file and the worker's port (#337, ADR-0010).

One small module that imports nothing from the player, so every module may use it, including the ones music.py loads
while it starts (a module music.py loads must not import music at load time, ADR-0010). The values are the same as
the copies each module computed from its own __file__ before, in both spellings (see ROOT and HERE); modules keep
their own names for them (music.HERE, music.DB, ffmpeg_tool.HERE ...), which tests patch and code reads at call
time.

Copies that stay on purpose, checked by tests/repo/test_player_paths.py: the exe (desktop/windows/exe/Shell.cs) is
compiled once and keeps its own port; desktop/windows/hotkeys/keys.py and updates.py are started by path by installed
exes and by a worker that has just updated, and run without this module (ADR-0010, rule 1).
"""

import os
from pathlib import Path

# The player folder: a git checkout or the folder the exe unpacked. Two spellings, each the one its users computed
# before: the Path users resolved it (links, junctions and mapped drives followed), the os.path users did not.
ROOT = Path(__file__).resolve().parent
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
DB = os.path.join(CACHE, "music.sqlite")        # the music database (music.py db())
SNIPPETS = os.path.join(CACHE, "snippets.sqlite")   # a few seconds of every archived recording (snippets.py, #543)
WORKER_LOCK = os.path.join(CACHE, "worker.lock")  # held by the one running worker (worker.py)

HOST = "127.0.0.1"
PORT = 8791                                     # the worker's HTTP server (server.py)

# A soak copy (#617): a copy of the player folder that a robot drives for hours beside the live player (#627). The
# environment says so (ADHD_SOAK=1) and names the copy's own port (ADHD_SOAK_PORT), so its worker never takes the live
# player's port; its folder, database, lock and logs are already its own, because they follow this file. A soak copy
# teaches and reports nothing outside itself: no platform feedback (feedback.targets), no background collection, no
# updates, no keys, no Windows volume (worker.py). A soak copy without a usable port of its own refuses to start.
SOAK = os.environ.get("ADHD_SOAK") == "1"
if SOAK:
    _port = os.environ.get("ADHD_SOAK_PORT", "")
    if not _port.isdigit() or not 1024 <= int(_port) <= 65535 or int(_port) == PORT:
        raise ValueError(f"a soak copy needs ADHD_SOAK_PORT, a free port of its own other than {PORT}, not {_port!r}")
    PORT = int(_port)
PLAYER_URL = f"http://{HOST}:{PORT}/"           # the player page
