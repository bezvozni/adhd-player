# -*- coding: utf-8 -*-
"""The worker's log: a console shows each line; a hidden process (pythonw) appends to cache/worker.log.

Past MAX_BYTES the log moves to worker.log.1, one older file kept, as cache/keys.log and cache/volume.log do (#252).
The size comes from the position after the write, so a line costs no extra look at the disk; only a log past the cap
is looked at again before it moves."""
import os
import sys
import threading
import time

import player_paths

HERE = player_paths.HERE
MAX_BYTES = 10 * 1024 * 1024   # cache/worker.log moves to worker.log.1 past this size
_ROTATE = threading.Lock()     # one thread moves the log at a time, so a second move never puts a new log over .1


def log(*a):
    line = " ".join(str(x) for x in a)
    if sys.stderr and getattr(sys.stderr, "isatty", lambda: False)():  # a console: show it
        print(time.strftime("%H:%M:%S"), line, file=sys.stderr, flush=True)
    else:  # hidden (pythonw, however started): the worker and hotkeys write here
        path = os.path.join(HERE, "cache", "worker.log")
        text = time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
            size = f.tell()   # appended: the file's end, which is its size
        if size > MAX_BYTES:
            with _ROTATE:
                _rotate(path, text)


def _rotate(path, text):
    """worker.log moves to worker.log.1 (an older .1 is replaced). Windows refuses the move while another process
    holds either file; the line is already written, and the next line tries again. Should the move keep failing,
    past twice the cap the log starts over in place with the line just written, so the disk stays bounded and the
    newest line is kept (as cache/keys.log)."""
    size = 0
    try:
        size = os.path.getsize(path)   # another thread or process may have just moved it
        if size > MAX_BYTES:
            os.replace(path, path + ".1")
    except OSError:
        if size > 2 * MAX_BYTES:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            except OSError:
                pass
