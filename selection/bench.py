"""Offline chronological replay bench for recommendation models and feature sets (M64).

Reads a player SQLite database strictly read-only (`?mode=ro` + `PRAGMA query_only = ON`)
and replays recorded listening outcomes (`plays`) in strict chronological order so every
prediction at step `t` uses only outcomes observed in `0 .. t-1` (zero future leakage).

Usage:
    python -X utf8 -B -m selection.bench --db path/to/music.sqlite
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3
from typing import Callable

import numpy as np


SESSION_GAP_SECONDS = 30 * 60
POSITIVE_REWARD = 0.5
NEGATIVE_REWARD = 0.0
GENERIC_POOL_SOURCES = {"", "youtube_recommendations"}
FINISH_PLAYS = ("done", "early", "alt_x")   # plays the finish rate counts, as retention.FINISH_PLAYS (#566)


@dataclass
class PlayEvent:
    play_id: int
    at: str
    ts: float
    video_id: str
    title: str
    artist: str
    platform: str
    reward: float
    bet_score: float | None
    sources: list[tuple[str, str, str]] = field(default_factory=list)  # (source_id, kind, title)
    pool_source: str = ""
    temb: np.ndarray | None = None
    intro: np.ndarray | None = None
    jev_labels: list[str] = field(default_factory=list)
    clap: np.ndarray | None = None   # whole-track CLAP sound embedding (audio_features.clap_whole, #174)
    finished: bool | None = None     # heard through (plays.outcome 'done'), None when the database has no outcomes


def _parse_ts(value: str | None) -> float:
    if not value:
        return 0.0
    text = str(value).strip().replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).timestamp()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _primary_artist(artists: str | None) -> str:
    if not artists:
        return ""
    return artists.split(",")[0].strip().casefold()


def _platform(video_id: str) -> str:
    if video_id.startswith("sp:"):
        return "spotify"
    if video_id.startswith("sc:"):
        return "soundcloud"
    if video_id.startswith("tt:"):
        return "tiktok"
    return "youtube"


def _unit_vec(blob: bytes | None, dtype: str) -> np.ndarray | None:
    """Unit vector from a stored blob. `temb` holds float16 (`<f2`, diversity.vectors);
    `intro_signature` holds float32 (`<f4`, intro.cache)."""
    size = np.dtype(dtype).itemsize
    if not blob or len(blob) < size or len(blob) % size != 0:
        return None
    vec = np.frombuffer(blob, dtype=dtype).astype(np.float64, copy=True)
    if not np.all(np.isfinite(vec)):
        return None
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 1e-12 else None


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return bool(con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone())


def load_history(db_path: str | Path) -> list[PlayEvent]:
    """Load chronological play history and attached features strictly read-only."""
    path = Path(db_path).resolve()
    con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        con.execute("PRAGMA query_only = ON")
        if not _table_exists(con, "plays"):
            return []
        cols = {r[1] for r in con.execute("PRAGMA table_info(plays)")}
        bet_col = "bet_score" if "bet_score" in cols else "NULL"
        outcome_col = "outcome" if "outcome" in cols else "NULL"
        outcome_filter = "AND COALESCE(outcome, '') != 'unheard'" if "outcome" in cols else ""
        rows = con.execute(f"""
            SELECT id, at, videoId, title, artists, reward, {bet_col}, {outcome_col}
            FROM plays
            WHERE reward IS NOT NULL {outcome_filter}
            ORDER BY at ASC, id ASC
        """).fetchall()
        if not rows:
            return []
        vids = sorted({r[2] for r in rows if r[2]})
        vids_json = json.dumps(vids)

        pool_src: dict[str, str] = {}
        if _table_exists(con, "pool"):
            for vid, src in con.execute(
                "SELECT videoId, source FROM pool WHERE videoId IN (SELECT value FROM json_each(?))",
                (vids_json,),
            ):
                pool_src[vid] = src or ""

        sources_by_vid: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        if _table_exists(con, "track_sources") and _table_exists(con, "sources"):
            for vid, sid, kind, title, key in con.execute("""
                SELECT ts.videoId, s.source_id, s.kind, COALESCE(s.title, s.key, ''), COALESCE(s.key, '')
                FROM track_sources ts
                JOIN sources s ON s.source_id = ts.source_id
                WHERE ts.videoId IN (SELECT value FROM json_each(?))
            """, (vids_json,)):
                sources_by_vid[vid].append((sid, kind or "", title or key))

        temb_by_vid: dict[str, np.ndarray] = {}
        if _table_exists(con, "temb"):
            for vid, blob in con.execute(
                "SELECT videoId, vec FROM temb WHERE videoId IN (SELECT value FROM json_each(?))",
                (vids_json,),
            ):
                vec = _unit_vec(blob, "<f2")
                if vec is not None:
                    temb_by_vid[vid] = vec

        intro_by_vid: dict[str, np.ndarray] = {}
        if _table_exists(con, "intro_track") and _table_exists(con, "intro_signature"):
            for vid, blob in con.execute("""
                SELECT t.videoId, s.features
                FROM intro_track t
                JOIN intro_signature s ON s.audio_key = t.audio_key
                WHERE t.videoId IN (SELECT value FROM json_each(?))
                ORDER BY s.version ASC
            """, (vids_json,)):
                vec = _unit_vec(blob, "<f4")
                if vec is not None:
                    intro_by_vid[vid] = vec

        clap_by_vid: dict[str, np.ndarray] = {}
        if _table_exists(con, "audio_features"):
            for vid, blob in con.execute(
                "SELECT videoId, clap_whole FROM audio_features WHERE videoId IN (SELECT value FROM json_each(?))",
                (vids_json,),
            ):
                vec = _unit_vec(blob, "<f2")
                if vec is not None:
                    clap_by_vid[vid] = vec

        jev_by_vid: dict[str, list[str]] = defaultdict(list)
        if _table_exists(con, "jev_mood"):
            jcols = {r[1] for r in con.execute("PRAGMA table_info(jev_mood)")}
            energy_col = "energy" if "energy" in jcols else "NULL"
            for vid, mood, energy in con.execute(f"""
                SELECT videoId, mood, {energy_col}
                FROM jev_mood
                WHERE status = 'ready' AND videoId IN (SELECT value FROM json_each(?))
            """, (vids_json,)):
                if mood and mood != "unknown":
                    jev_by_vid[vid].append(f"mood:{mood}")
                if energy and energy != "unknown":
                    jev_by_vid[vid].append(f"energy:{energy}")

        events: list[PlayEvent] = []
        for play_id, at, vid, title, artists, reward, bet_score, outcome in rows:
            if not vid or reward is None or not math.isfinite(float(reward)):
                continue
            bet = float(bet_score) if bet_score is not None and math.isfinite(float(bet_score)) else None
            events.append(PlayEvent(
                play_id=int(play_id),
                at=str(at or ""),
                ts=_parse_ts(at),
                video_id=vid,
                title=title or "",
                artist=_primary_artist(artists),
                platform=_platform(vid),
                reward=float(reward),
                bet_score=bet,
                sources=sources_by_vid.get(vid, []),
                pool_source=pool_src.get(vid, ""),
                temb=temb_by_vid.get(vid),
                intro=intro_by_vid.get(vid),
                jev_labels=sorted(set(jev_by_vid.get(vid, []))),
                clap=clap_by_vid.get(vid),
                finished=(outcome == "done") if outcome in FINISH_PLAYS else None,   # a like or an old 'end' row: none
            ))
        return events
    finally:
        con.close()


# ---- Online base signals (strictly causal: predict before observe) ----

class BasePredictor:
    name = "base"

    def predict(self, event: PlayEvent) -> float | None:
        raise NotImplementedError

    def observe(self, event: PlayEvent) -> None:
        pass


class RecordedBet(BasePredictor):
    """Live player's historical bet_score recorded when the track aired."""

    name = "recorded_bet"

    def predict(self, event: PlayEvent) -> float | None:
        return event.bet_score


class GlobalMean(BasePredictor):
    """Sanity baseline: running global mean reward."""

    name = "global_mean"

    def __init__(self):
        self.n = 0
        self.total = 0.0

    def predict(self, event: PlayEvent) -> float:
        return self.total / self.n if self.n else 0.0

    def observe(self, event: PlayEvent) -> None:
        self.n += 1
        self.total += event.reward


class ProvenanceSignal(BasePredictor):
    """Online Bayesian-smoothed mean over platform provenance (playlists, mixes, radios, shelves, artist)."""

    name = "source_only"

    def __init__(self, prior_strength: float = 3.0):
        self.prior_strength = prior_strength
        self.global_n = 0
        self.global_sum = 0.0
        self.stats: dict[str, list[float]] = {}  # key -> [count, sum_reward]

    def _keys(self, event: PlayEvent) -> list[tuple[str, float]]:
        keys: list[tuple[str, float]] = []
        non_hist = [(sid, kind, title) for sid, kind, title in event.sources if kind != "historical"]
        for sid, kind, _ in non_hist:
            weight = 2.0 if kind in ("playlist", "mix", "radio", "search", "shelf") else 1.2
            keys.append((f"src:{sid}", weight))
        if event.pool_source and event.pool_source not in GENERIC_POOL_SOURCES:
            keys.append((f"pool:{event.pool_source}", 1.0))
        if event.artist:
            keys.append((f"art:{event.artist}", 1.5))
        keys.append((f"pf:{event.platform}", 0.4))
        return keys

    def predict(self, event: PlayEvent) -> float:
        prior = self.global_sum / self.global_n if self.global_n else 0.0
        weighted, total_w = 0.0, 0.0
        for key, weight in self._keys(event):
            n, s = self.stats.get(key, (0.0, 0.0))
            if n <= 0:
                continue
            est = (s + self.prior_strength * prior) / (n + self.prior_strength)
            # Confidence scales with observations so strong sources outweigh weak ones.
            conf = weight * (n / (n + self.prior_strength))
            weighted += conf * est
            total_w += conf
        if total_w <= 0:
            return prior
        return (weighted + 0.25 * prior) / (total_w + 0.25)

    def observe(self, event: PlayEvent) -> None:
        self.global_n += 1
        self.global_sum += event.reward
        for key, _ in self._keys(event):
            entry = self.stats.get(key)
            if entry is None:
                self.stats[key] = [1.0, event.reward]
            else:
                entry[0] += 1.0
                entry[1] += event.reward


class SessionSignal(BasePredictor):
    """Track-specific short-term session affinity (excludes track-independent streak momentum).

    Measures how well this candidate matches recent tracks in the current session by shared
    non-historical source, artist, acoustic intro, or text vector.
    """

    name = "session_affinity"

    def __init__(self, decay: float = 0.72, window: int = 12):
        self.decay = decay
        self.window = window
        self.recent: list[PlayEvent] = []

    def _same_session(self, event: PlayEvent) -> list[PlayEvent]:
        if not self.recent:
            return []
        if event.ts <= 0:
            return self.recent[-self.window:]
        session: list[PlayEvent] = []
        cursor = event.ts
        for prev in reversed(self.recent[-self.window:]):
            if prev.ts > 0 and cursor - prev.ts > SESSION_GAP_SECONDS:
                break
            session.append(prev)
            if prev.ts > 0:
                cursor = prev.ts
        return session

    def predict(self, event: PlayEvent) -> float:
        session = self._same_session(event)
        if not session:
            return 0.0
        event_sids = {sid for sid, kind, _ in event.sources if kind != "historical"}
        aff_num = aff_den = 0.0
        for idx, prev in enumerate(session):
            w = self.decay ** idx
            prev_sids = {sid for sid, kind, _ in prev.sources if kind != "historical"}
            overlap = bool(event_sids and prev_sids and (event_sids & prev_sids))
            same_artist = bool(event.artist and event.artist == prev.artist)
            sim = 1.0 if same_artist else (0.75 if overlap else 0.0)
            if event.intro is not None and prev.intro is not None and event.intro.shape == prev.intro.shape:
                sim = max(sim, max(0.0, float(event.intro @ prev.intro)) * 0.6)
            if event.temb is not None and prev.temb is not None and event.temb.shape == prev.temb.shape:
                sim = max(sim, max(0.0, float(event.temb @ prev.temb)) * 0.4)
            if sim > 0.05:
                aff_num += w * sim * prev.reward
                aff_den += w * sim
        return aff_num / aff_den if aff_den > 1e-9 else 0.0

    def observe(self, event: PlayEvent) -> None:
        self.recent.append(event)
        if len(self.recent) > self.window * 2:
            self.recent = self.recent[-self.window:]


class VectorKNNSignal(BasePredictor):
    """Causal cosine k-NN over any unit vector attached to PlayEvent (`temb`, `intro`, or future CLAP/MERT)."""

    def __init__(self, name: str, getter: Callable[[PlayEvent], np.ndarray | None], k: int = 20, power: float = 2.0):
        self.name = name
        self.getter = getter
        self.k = k
        self.power = power
        self.vecs: list[np.ndarray] = []
        self.rewards: list[float] = []
        self._dim: int | None = None

    def predict(self, event: PlayEvent) -> float:
        v = self.getter(event)
        if v is None or not self.vecs:
            return 0.0
        if self._dim is not None and v.shape[0] != self._dim:
            return 0.0
        mat = np.asarray(self.vecs, dtype=np.float64)
        sims = mat @ v
        if len(sims) > self.k:
            idx = np.argpartition(-sims, self.k)[:self.k]
        else:
            idx = np.arange(len(sims))
        pos = np.clip(sims[idx], 0.0, None) ** self.power
        denom = float(pos.sum())
        if denom <= 1e-12:
            return 0.0
        rew = np.asarray([self.rewards[i] for i in idx], dtype=np.float64)
        return float((pos * rew).sum() / denom)

    def observe(self, event: PlayEvent) -> None:
        v = self.getter(event)
        if v is None:
            return
        if self._dim is None:
            self._dim = v.shape[0]
        if v.shape[0] != self._dim:
            return
        self.vecs.append(v)
        self.rewards.append(event.reward)


class SessionVectorSignal(BasePredictor):
    """Pull toward / push away from what sounded like the last plays of this session (#174).

    Similarity is the cosine of vectors centred on the running mean of every vector seen so far, so two tracks count
    as alike only when they are closer than two tracks of the archive usually are. The newest play counts most.
    """

    def __init__(self, name: str, getter: Callable[[PlayEvent], np.ndarray | None], decay: float = 0.7,
                 window: int = 10):
        self.name = name
        self.getter = getter
        self.decay = decay
        self.window = window
        self.recent: list[tuple[float, np.ndarray, float]] = []   # (ts, raw vector, reward): centred when used
        self.total: np.ndarray | None = None
        self.count = 0

    def _centred(self, v: np.ndarray) -> np.ndarray | None:
        if self.total is None or self.count < 2:
            return None
        c = v - self.total / self.count
        norm = float(np.linalg.norm(c))
        return c / norm if norm > 1e-12 else None

    def predict(self, event: PlayEvent) -> float:
        v = self.getter(event)
        if v is None or self.total is None or v.shape != self.total.shape:
            return 0.0
        cv = self._centred(v)
        if cv is None:
            return 0.0
        num = den = 0.0
        cursor = event.ts
        for idx, (ts, pv, reward) in enumerate(reversed(self.recent[-self.window:])):
            if ts > 0 and cursor > 0 and cursor - ts > SESSION_GAP_SECONDS:
                break
            cursor = ts or cursor
            cp = self._centred(pv)
            if cp is None:
                continue
            sim = float(cv @ cp)
            w = self.decay ** idx
            num += w * sim * reward
            den += w
        return num / den if den > 1e-9 else 0.0

    def observe(self, event: PlayEvent) -> None:
        v = self.getter(event)
        if v is None:
            return
        if self.total is None:
            self.total = np.zeros_like(v)
        if v.shape != self.total.shape:
            return
        self.total = self.total + v
        self.count += 1
        self.recent.append((event.ts, v, event.reward))
        if len(self.recent) > self.window * 2:
            self.recent = self.recent[-self.window:]


class JevMoodSignal(BasePredictor):
    """Online Bayesian mean per ready `jev_mood` label (mood/energy)."""

    name = "jev_only"

    def __init__(self, prior_strength: float = 4.0):
        self.prior_strength = prior_strength
        self.global_n = 0
        self.global_sum = 0.0
        self.stats: dict[str, list[float]] = {}

    def predict(self, event: PlayEvent) -> float:
        prior = self.global_sum / self.global_n if self.global_n else 0.0
        if not event.jev_labels:
            return prior
        vals = []
        for label in event.jev_labels:
            n, s = self.stats.get(label, (0.0, 0.0))
            if n > 0:
                vals.append((s + self.prior_strength * prior) / (n + self.prior_strength))
        return sum(vals) / len(vals) if vals else prior

    def observe(self, event: PlayEvent) -> None:
        self.global_n += 1
        self.global_sum += event.reward
        for label in event.jev_labels:
            entry = self.stats.get(label)
            if entry is None:
                self.stats[label] = [1.0, event.reward]
            else:
                entry[0] += 1.0
                entry[1] += event.reward


class OnlineRidgeCombiner(BasePredictor):
    """Online L2-regularized linear combiner (learned weights over base signals, zero leakage)."""

    def __init__(self, name: str, signals: list[BasePredictor], l2: float = 10.0, forget: float = 0.998):
        self.name = name
        self.signals = signals
        self.l2 = l2
        self.forget = forget
        d = len(signals) + 1  # +1 for bias intercept
        self.A = np.eye(d, dtype=np.float64) * l2
        self.b = np.zeros(d, dtype=np.float64)
        self._last_x: np.ndarray | None = None

    def weights(self) -> dict[str, float]:
        w = np.linalg.solve(self.A, self.b)
        out = {"bias": round(float(w[0]), 4)}
        for sig, val in zip(self.signals, w[1:]):
            out[sig.name] = round(float(val), 4)
        return out

    def predict(self, event: PlayEvent) -> float:
        feats = [1.0] + [float(sig.predict(event) or 0.0) for sig in self.signals]
        x = np.asarray(feats, dtype=np.float64)
        self._last_x = x
        w = np.linalg.solve(self.A, self.b)
        return float(np.clip(x @ w, -1.5, 1.5))

    def observe(self, event: PlayEvent) -> None:
        x = self._last_x
        if x is not None:
            # Exponential forgetting keeps weights responsive while preserving L2 anchor.
            self.A = self.forget * self.A + (1.0 - self.forget) * np.eye(len(x)) * self.l2 + np.outer(x, x)
            self.b = self.forget * self.b + x * event.reward
        for sig in self.signals:
            sig.observe(event)
        self._last_x = None


# ---- Metrics ----

def roc_auc(scores: list[float], labels: list[int]) -> float | None:
    """Exact rank-based ROC-AUC with average ties (no external dependency)."""
    pos = sum(labels)
    neg = len(labels) - pos
    if pos == 0 or neg == 0:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            if labels[order[k]] == 1:
                rank_sum += avg_rank
        i = j + 1
    return (rank_sum - pos * (pos + 1) / 2.0) / (pos * neg)


def pearson_r(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    a = np.asarray(xs, dtype=np.float64)
    b = np.asarray(ys, dtype=np.float64)
    sa, sb = float(a.std()), float(b.std())
    if sa <= 1e-12 or sb <= 1e-12:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def summarize_predictions(preds: list[tuple[float, float, int]]) -> dict:
    """Compute interpretable listening metrics from `(predicted, actual_reward, session_id)` tuples."""
    if not preds:
        return {"n": 0, "auc": None, "sess_auc": None, "corr": None, "mae": None,
                "top25_keep": None, "bot25_keep": None}
    xs = [p for p, _, _ in preds]
    ys = [r for _, r, _ in preds]
    auc_pairs = [(p, 1 if r >= POSITIVE_REWARD else 0) for p, r, _ in preds
                 if r >= POSITIVE_REWARD or r < NEGATIVE_REWARD]
    auc = roc_auc([p for p, _ in auc_pairs], [y for _, y in auc_pairs]) if auc_pairs else None
    by_session: dict[int, list[tuple[float, int]]] = defaultdict(list)
    for p, r, sid in preds:
        if r >= POSITIVE_REWARD or r < NEGATIVE_REWARD:
            by_session[sid].append((p, 1 if r >= POSITIVE_REWARD else 0))
    sess_aucs = []
    for group in by_session.values():
        val = roc_auc([p for p, _ in group], [y for _, y in group])
        if val is not None:
            sess_aucs.append(val)
    sess_auc = float(np.mean(sess_aucs)) if sess_aucs else None
    corr = pearson_r(xs, ys)
    mae = float(np.mean(np.abs(np.asarray(xs) - np.asarray(ys))))
    ordered = sorted(preds, key=lambda pair: -pair[0])
    q = max(1, len(ordered) // 4)
    top25 = sum(1 for _, r, _ in ordered[:q] if r >= POSITIVE_REWARD) / q
    bot25 = sum(1 for _, r, _ in ordered[-q:] if r >= POSITIVE_REWARD) / q
    return {
        "n": len(preds),
        "auc": round(auc, 4) if auc is not None else None,
        "sess_auc": round(sess_auc, 4) if sess_auc is not None else None,
        "corr": round(corr, 4) if corr is not None else None,
        "mae": round(mae, 4),
        "top25_keep": round(100.0 * top25, 1),
        "bot25_keep": round(100.0 * bot25, 1),
    }


def default_models() -> list[BasePredictor]:
    return [
        RecordedBet(),
        GlobalMean(),
        ProvenanceSignal(),
        SessionSignal(),
        VectorKNNSignal("intro_only", lambda e: e.intro),
        VectorKNNSignal("temb_only", lambda e: e.temb),
        JevMoodSignal(),
        OnlineRidgeCombiner("source+session", [ProvenanceSignal(), SessionSignal()]),
        OnlineRidgeCombiner("source+intro", [
            ProvenanceSignal(), VectorKNNSignal("intro_only", lambda e: e.intro),
        ]),
        OnlineRidgeCombiner("source+session+intro", [
            ProvenanceSignal(), SessionSignal(), VectorKNNSignal("intro_only", lambda e: e.intro),
        ]),
        OnlineRidgeCombiner("all_existing", [
            ProvenanceSignal(),
            SessionSignal(),
            VectorKNNSignal("intro_only", lambda e: e.intro),
            VectorKNNSignal("temb_only", lambda e: e.temb),
            JevMoodSignal(),
        ]),
        VectorKNNSignal("clap_knn", lambda e: e.clap),
        SessionVectorSignal("clap_session", lambda e: e.clap),
        OnlineRidgeCombiner("source+clap_knn", [
            ProvenanceSignal(), VectorKNNSignal("clap_knn", lambda e: e.clap),
        ]),
        OnlineRidgeCombiner("source+clap_session", [
            ProvenanceSignal(), SessionVectorSignal("clap_session", lambda e: e.clap),
        ]),
        OnlineRidgeCombiner("source+clap_both", [
            ProvenanceSignal(), VectorKNNSignal("clap_knn", lambda e: e.clap),
            SessionVectorSignal("clap_session", lambda e: e.clap),
        ]),
    ]


def evaluate(events: list[PlayEvent], models: list[BasePredictor] | None = None, warmup: int = 30) -> dict:
    """Run strict chronological replay: predict step `t` strictly before observing step `t`."""
    models = default_models() if models is None else models
    collected: dict[str, list[tuple[float, float, int]]] = {m.name: [] for m in models}
    session_id = 0
    prev_ts = 0.0
    for idx, event in enumerate(events):
        if idx > 0 and event.ts > 0 and prev_ts > 0 and event.ts - prev_ts > SESSION_GAP_SECONDS:
            session_id += 1
        if event.ts > 0:
            prev_ts = event.ts
        for model in models:
            pred = model.predict(event)
            if idx >= warmup and pred is not None and math.isfinite(pred):
                collected[model.name].append((float(pred), event.reward, session_id))
            model.observe(event)
    metrics = {m.name: summarize_predictions(collected[m.name]) for m in models}
    weights = {m.name: m.weights() for m in models if isinstance(m, OnlineRidgeCombiner)}
    return {
        "total_events": len(events),
        "warmup": warmup,
        "evaluated_events": max(0, len(events) - warmup),
        "metrics": metrics,
        "weights": weights,
        "source_breakdown": source_extremes(events),
        "finish_rate": finish_rate(events),
    }


def finish_rate(events: list[PlayEvent]) -> dict:
    """#566 (the owner, 2027-01-01): the player's main measure, the share of plays heard through, over the whole
    history, its last 7 days and its last listening session (up to a pause of SESSION_GAP_SECONDS), as the worker
    shows it on the panel (retention.finish_rate). A change to the picks states it before and after in its PR.
    {window: {"done": n, "plays": n, "percent": x or None}}; empty when the database records no outcomes."""
    known = [e for e in events if e.finished is not None]
    if not known:
        return {}
    last = max(e.ts for e in known)
    session_start = last
    for e in sorted(known, key=lambda e: e.ts, reverse=True):
        if session_start - e.ts > SESSION_GAP_SECONDS:
            break
        session_start = e.ts
    windows = {"all": known, "last_7_days": [e for e in known if last - e.ts <= 7 * 86400],
               "last_session": [e for e in known if e.ts >= session_start]}
    out = {}
    for name, group in windows.items():
        done = sum(e.finished for e in group)
        out[name] = {"done": done, "plays": len(group),
                     "percent": round(100.0 * done / len(group), 1) if group else None}
    return out


def source_extremes(events: list[PlayEvent], min_plays: int = 4, limit: int = 6) -> dict:
    """Summarize which non-historical platform sources actually hold vs lose the listener."""
    buckets: dict[str, list] = {}
    for event in events:
        for sid, kind, title in event.sources:
            if kind == "historical":
                continue
            entry = buckets.setdefault(sid, [title or sid[:12], kind, 0, 0.0, 0])
            entry[2] += 1
            entry[3] += event.reward
            if event.reward >= POSITIVE_REWARD:
                entry[4] += 1
    ranked = [
        {"title": title, "kind": kind, "plays": n, "avg_reward": round(total / n, 3),
         "keep_pct": round(100.0 * kept / n, 1)}
        for title, kind, n, total, kept in buckets.values()
        if n >= min_plays
    ]
    ranked.sort(key=lambda r: (-r["avg_reward"], -r["plays"]))
    return {"best": ranked[:limit], "worst": list(reversed(ranked[-limit:])) if len(ranked) >= limit else []}


def format_report(report: dict) -> str:
    lines = [
        f"Chronological replay: {report['total_events']} plays (warmup={report['warmup']}, evaluated={report['evaluated_events']})",
        "",
        f"{'Model':<22} {'N':>5} {'AUC':>7} {'SessAUC':>8} {'Corr':>7} {'MAE':>7} {'Top25%':>8} {'Bot25%':>8}",
        "-" * 79,
    ]
    for name, m in report["metrics"].items():
        auc = f"{m['auc']:.4f}" if m["auc"] is not None else "   n/a"
        sauc = f"{m['sess_auc']:.4f}" if m["sess_auc"] is not None else "    n/a"
        corr = f"{m['corr']:+.4f}" if m["corr"] is not None else "   n/a"
        mae = f"{m['mae']:.4f}" if m["mae"] is not None else "   n/a"
        top = f"{m['top25_keep']:5.1f}%" if m["top25_keep"] is not None else "   n/a"
        bot = f"{m['bot25_keep']:5.1f}%" if m["bot25_keep"] is not None else "   n/a"
        lines.append(f"{name:<22} {m['n']:>5} {auc:>7} {sauc:>8} {corr:>7} {mae:>7} {top:>8} {bot:>8}")
    if "all_existing" in report["weights"]:
        lines.append("")
        lines.append("Learned online weights (all_existing at end of replay):")
        for k, v in report["weights"]["all_existing"].items():
            lines.append(f"  {k:<16} {v:+.4f}")
    sb = report.get("source_breakdown") or {}
    if sb.get("best"):
        lines.append("")
        lines.append("Best platform sources (min 4 plays):")
        for row in sb["best"]:
            lines.append(f"  {row['avg_reward']:+.3f} ({row['keep_pct']:5.1f}% keep, n={row['plays']:>2}) [{row['kind']}] {row['title'][:55]}")
    if sb.get("worst"):
        lines.append("")
        lines.append("Worst platform sources (min 4 plays):")
        for row in sb["worst"]:
            lines.append(f"  {row['avg_reward']:+.3f} ({row['keep_pct']:5.1f}% keep, n={row['plays']:>2}) [{row['kind']}] {row['title'][:55]}")
    fr = report.get("finish_rate") or {}
    if fr:
        lines.append("")
        lines.append("Finish rate (heard through), the player's main measure (#566):")
        for name, label in (("all", "whole history"), ("last_7_days", "last 7 days"), ("last_session", "last session")):
            w = fr.get(name) or {}
            if w.get("plays"):
                lines.append(f"  {label:<14} {w['percent']:5.1f}%  ({w['done']} of {w['plays']})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline chronological recommendation bench (M64).")
    parser.add_argument("--db", required=True, help="Path to SQLite database (opened strictly read-only)")
    parser.add_argument("--warmup", type=int, default=30, help="Initial plays used before scoring metrics")
    parser.add_argument("--json", action="store_true", help="Emit JSON report instead of a text table")
    args = parser.parse_args(argv)
    events = load_history(args.db)
    report = evaluate(events, warmup=args.warmup)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
