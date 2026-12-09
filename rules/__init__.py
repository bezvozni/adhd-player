# -*- coding: utf-8 -*-
"""The two main criteria, each its own module (2026-10-24): modern (2022+) and without distracting vocals are
judged by two separate modules, one for how modern a track is and one for how distracting its vocals are, each from
many indirect signs.

  modernity.assess(con, track) -> Assessment(score 0..1 = confidence the track is a 2022+ original, evidence)
  vocal.assess(con, track)     -> Assessment(score 0..1 = strength of distracting vocals, evidence)

Each signal adds or subtracts weight and writes one line of evidence; scores and evidence are cached in tracks
(modern_score / modern_evidence, vocal_score / vocal_evidence). New signals are added inside the module only.
"""
from dataclasses import dataclass, field


@dataclass
class Assessment:
    score: float
    evidence: list = field(default_factory=list)
    hard: bool = False   # a decisive signal (e.g. an earlier release found) — no weighing needed

    def text(self):
        return "; ".join(self.evidence)[:500]


def clamp(x):
    return max(0.0, min(1.0, x))
