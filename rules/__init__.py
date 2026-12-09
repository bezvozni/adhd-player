# -*- coding: utf-8 -*-
"""The owner's two main criteria, each its own module (2026-10-24: "современное после 2022 и без отвлекающего вокала должны
разрабатываться в двух разных модулях определения уровня современности и силы отвлекающего эффекта вокала по самым
разным косвенным признакам").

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
