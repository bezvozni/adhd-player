# -*- coding: utf-8 -*-
"""The worker's log: a console shows each line; a hidden process (pythonw) appends to cache/worker.log."""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def log(*a):
    line = " ".join(str(x) for x in a)
    if sys.stderr and getattr(sys.stderr, "isatty", lambda: False)():  # a console: show it
        print(time.strftime("%H:%M:%S"), line, file=sys.stderr, flush=True)
    else:  # hidden (pythonw, however started): the worker and hotkeys write here
        with open(os.path.join(HERE, "cache", "worker.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
