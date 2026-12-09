#!/usr/bin/env python3
"""Offline bench: which signals tell a skip from a keep, on the listener's own history.

Usage:
    python3 bench.py DATASET.json [FEATURES.jsonl ...] [--out report.json]

DATASET.json is exported from the player's database by `export_dataset.py` (plays + per-track
metadata + intro signatures). FEATURES.jsonl comes from `../features/extract.py`. Both stay on the
listener's machine or in a private sandbox; nothing personal is committed.

Label: a play is a *skip* when it ended early ('early', 'alt_x'), a *keep* when it ended
('done', 'end') or was liked. Everything is scored with ROC AUC: 0.5 = coin toss, 1.0 = perfect.

Variants (each is a way to score a track before it plays):
  A  current system      bet_score the player computed when it queued the track
  B  platform + Jev      platform one-hot, Jev energy (what metadata alone gives)
  C  intro signature     the existing 84-number acoustic fingerprint of the first 8 s (intro.py)
  D  Essentia            interpretable features of the whole track and its first 30 s
  E  session             previous outcome + how similar this track sounds to the previous one
  F  GPU taggers         PANNs AudioSet classes and CLAP text-prompt similarities (from the PC GPU run)
  G  session + sound     E plus the sound features of the current track
Variants B-E are logistic regressions scored with time-ordered folds (train on the past, test on the
next day), so they never see the future.
"""
import argparse
import ast
import json
import math
from collections import defaultdict

import numpy as np

SKIP = {"early", "alt_x"}
KEEP = {"done", "end", "like"}


def auc(y, s):
    y, s = np.asarray(y), np.asarray(s, dtype=float)
    pos, neg = s[y == 1], s[y == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    order = np.argsort(np.concatenate([pos, neg]), kind="mergesort")
    ranks = np.empty(len(order))
    ranks[order] = np.arange(1, len(order) + 1)
    # average ranks for ties
    allv = np.concatenate([pos, neg])
    for v in np.unique(allv):
        idx = allv == v
        ranks[idx] = ranks[idx].mean()
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def platform(v):
    return "spotify" if v.startswith("sp:") else "soundcloud" if v.startswith("sc:") else \
        "tiktok" if v.startswith("tt:") else "youtube"


def intro_vec(row):
    if not row or row.get("version") not in (3, "3"):
        return None
    blob = row["features"]
    if isinstance(blob, str):
        blob = ast.literal_eval(blob)
    v = np.frombuffer(blob, dtype="<f4")
    return v if v.size == 84 else None


def logistic(X, y, l2=1.0, iters=300):
    """Small ridge logistic regression (Newton), no sklearn needed."""
    X = np.hstack([X, np.ones((len(X), 1))])
    w = np.zeros(X.shape[1])
    reg = l2 * np.eye(X.shape[1])
    reg[-1, -1] = 0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-X @ w))
        g = X.T @ (p - y) + reg @ w
        H = (X * (p * (1 - p))[:, None]).T @ X + reg
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return w


def predict(w, X):
    return 1 / (1 + np.exp(-(np.hstack([X, np.ones((len(X), 1))]) @ w)))


def forward_folds(days):
    """Train on all earlier days, test on the next day."""
    uniq = sorted(set(days))
    for d in uniq[2:]:
        yield [i for i, x in enumerate(days) if x < d], [i for i, x in enumerate(days) if x == d]


def evaluate(rows, featurize, l2=1.0):
    """rows: list of plays (dicts with y, day). featurize(row) -> vector or None."""
    use = [(r, featurize(r)) for r in rows]
    use = [(r, x) for r, x in use if x is not None]
    if len(use) < 30:
        return {"n": len(use), "auc": None}
    X = np.array([x for _, x in use], dtype=float)
    y = np.array([r["y"] for r, _ in use])
    days = [r["day"] for r, _ in use]
    scores, truth = [], []
    for tr, te in forward_folds(days):
        if len(set(y[tr])) < 2 or not te:
            continue
        mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-9
        w = logistic((X[tr] - mu) / sd, y[tr], l2=l2)
        scores += list(predict(w, (X[te] - mu) / sd))
        truth += list(y[te])
    return {"n": len(use), "tested": len(truth), "auc": round(auc(truth, scores), 3) if truth else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset")
    ap.add_argument("features", nargs="*")
    ap.add_argument("--out")
    a = ap.parse_args()
    d = json.load(open(a.dataset, encoding="utf-8"))
    ess = {}
    for path in a.features:
        for line in open(path, encoding="utf-8"):
            row = json.loads(line)
            if "features" in row:
                key = row["key"].replace("_", ":", 1) if row["key"][:3] in ("sc_", "sp_", "tt_") else row["key"]
                ess.setdefault(key, {}).update(row["features"])
    names = sorted({k for f in ess.values() for k in f})
    groups = {
        "D_essentia": [k for k in names if k.startswith(("whole_", "intro_"))],
        "F_clap": [k for k in names if k.startswith("clap_")],
        "F_panns": [k for k in names if k.startswith("panns_")],
    }

    rows = []
    prev = None
    for p in d["plays"]:
        if p["outcome"] not in SKIP | KEEP:
            continue
        r = dict(p, y=1 if p["outcome"] in SKIP else 0, day=p["at"][:10])
        # session context: previous play within 15 minutes of this one
        r["prev"] = prev if prev and prev["day"] == r["day"] else None
        rows.append(r)
        prev = r
    # outcome summary
    report = {"plays": len(rows), "skip_rate": round(np.mean([r["y"] for r in rows]), 3)}

    # A: current system
    a_rows = [r for r in rows if r.get("bet_score") is not None]
    report["A_current_bet_score"] = {"n": len(a_rows),
                                     "auc": round(auc([r["y"] for r in a_rows], [-r["bet_score"] for r in a_rows]), 3)}

    jev = d.get("jev", {})
    energy = {"low": 0, "medium": 1, "high": 2}

    def f_meta(r):
        v = r["videoId"]
        j = jev.get(v) or {}
        e = energy.get(j.get("energy"))
        return [platform(v) == k for k in ("soundcloud", "spotify", "tiktok")] + [e if e is not None else 1, e is None]
    report["B_platform_jev"] = evaluate(rows, f_meta)

    intro = {v: intro_vec(x) for v, x in d.get("intro", {}).items()}
    report["C_intro_signature"] = evaluate(rows, lambda r: intro.get(r["videoId"]), l2=30.0)

    def vec(r, keys):
        f = ess.get(r["videoId"])
        if not f or not any(k in f for k in keys):
            return None
        return [f.get(k, 0.0) for k in keys]
    for name, keys in groups.items():
        if keys:
            report[name] = evaluate(rows, lambda r, keys=keys: vec(r, keys), l2=max(30.0, len(keys) / 2))

        # single features: which ones separate skip from keep on their own (no training, so no leakage)
        single = []
        have = [r for r in rows if r["videoId"] in ess]
        for k in names:
            sub = [r for r in have if k in ess[r["videoId"]]]
            if len(sub) < 60:
                continue
            y = [r["y"] for r in sub]
            s = [ess[r["videoId"]][k] for r in sub]
            a_ = auc(y, s)
            if not math.isnan(a_):
                kept = [v for v, t in zip(s, y) if t == 0]
                skipped = [v for v, t in zip(s, y) if t == 1]
                single.append({"feature": k, "plays": len(sub), "auc": round(a_, 3), "strength": round(abs(a_ - .5), 3),
                               "keep_median": round(float(np.median(kept)), 4),
                               "skip_median": round(float(np.median(skipped)), 4)})
        single.sort(key=lambda x: -x["strength"])
        report["single_features"] = {"plays": len(have), "tracks": len({r['videoId'] for r in have}),
                                     "top": single[:15]}

    # E: session — previous outcome, and sound similarity to the previous track (intro signature)
    def f_sess(r):
        p = r["prev"]
        if not p:
            return None
        a_, b_ = intro.get(r["videoId"]), intro.get(p["videoId"])
        sim = float(a_ @ b_ / (np.linalg.norm(a_) * np.linalg.norm(b_) + 1e-9)) if a_ is not None and b_ is not None else 0.0
        return [p["y"], sim, p["y"] * sim, a_ is None or b_ is None]
    report["E_session"] = evaluate(rows, f_sess)

    clap_keys = groups.get("F_clap") or []

    def f_sess_clap(r):
        """E with sound similarity measured on the CLAP profile instead of the intro signature."""
        p = r["prev"]
        if not p or not clap_keys:
            return None
        a_, b_ = vec(r, clap_keys), vec(p, clap_keys)
        if a_ is None or b_ is None:
            # Not a zero-filled row: whether a track has audio at all leaks the outcome (kept tracks get
            # archived, quickly skipped ones often never do), so pairs without audio are left out.
            return None
        a_, b_ = np.array(a_), np.array(b_)
        a_, b_ = a_ - a_.mean(), b_ - b_.mean()
        sim = float(a_ @ b_ / (np.linalg.norm(a_) * np.linalg.norm(b_) + 1e-9))
        return [p["y"], sim, p["y"] * sim]
    if clap_keys:
        report["E2_session_clap_similarity"] = evaluate(rows, f_sess_clap)
        # E on exactly the same plays, for a fair comparison
        report["E_session_same_plays_as_E2"] = evaluate(
            rows, lambda r: f_sess(r)[:1] if f_sess_clap(r) is not None else None)
    for name in ("F_clap", "D_essentia"):
        keys = groups.get(name)
        if keys:
            report["G_session_plus_" + name[2:]] = evaluate(
                rows, lambda r, keys=keys: (f_sess(r) + vec(r, keys)) if f_sess(r) and vec(r, keys) else None,
                l2=max(30.0, len(keys) / 2))
    # plain streak effect, no model
    after = defaultdict(list)
    for r in rows:
        if r["prev"]:
            after["after_skip" if r["prev"]["y"] else "after_keep"].append(r["y"])
    report["skip_rate_after"] = {k: {"n": len(v), "skip_rate": round(float(np.mean(v)), 3)} for k, v in after.items()}

    text = json.dumps(report, ensure_ascii=False, indent=1)
    print(text)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)


if __name__ == "__main__":
    main()
