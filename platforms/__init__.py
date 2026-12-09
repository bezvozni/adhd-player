# -*- coding: utf-8 -*-
"""Per-platform facts (2026-10-25: each platform may need a module of its own to tell
the release year and the presence of vocals reliably; some platforms state them directly).

Each module turns one platform's own track record into the same set of facts:
  id           "sp:<id>" / "sc:<id>"  (YouTube keeps the bare videoId)
  title, artists, duration_s, url
  years        [(year, how sure 0..1, where it is written)]   — direct release evidence from the platform
  vocal        [(+/-weight, where it is written)]             — + = sings / raps, - = instrumental
  hard_out     reason or None                                 — e.g. a compilation, a DJ mix
rules/modernity.py and rules/vocal.py read these facts (from_facts) next to their YouTube-side signals.
"""
import re

MIX = re.compile(r"\b(mix(tape)?|dj set|live set|set @|@ |b2b|podcast|radio show|episode|ep\.?\s*\d+|"
                 r"full album|compilation|megamix|continuous)\b", re.I)
INSTR = re.compile(r"instrumental|no vocals?|without vocals|без слов|без слів|без вокала", re.I)
VOCAL = re.compile(r"\b(vocals?|singer|sung|lyrics?|rap|rapper|feat\.?|ft\.|featuring|acapella|a cappella|"
                   r"song ?writer|chanson|vocal house)\b", re.I)
MAX_TRACK_S, MIN_TRACK_S = 9 * 60, 75
