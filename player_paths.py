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
PLAYER_URL = f"http://{HOST}:{PORT}/"           # the player page
