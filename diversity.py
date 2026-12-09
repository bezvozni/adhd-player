# -*- coding: utf-8 -*-
"""The owner 25.10: "если я нажал Alt+X — следующим треком я услышал что-то принципиально другое".

Candidates are not listened to (music.AUDIO is False), so a track's "style" is read from text:
  * family  — genre words in title / artist / where it came from (search query, playlist title), grouped into
              coarse families, so "different" means another kind of music, not another breakbeat;
  * meaning — bge-base text embedding of "artist — title · source" (catches what the word list misses);
  * origin  — the search query / playlist the track came from, and the artist.
away(): after a skip the next tracks are the ones farthest from the skipped ones (newest skip counts most),
still taken from the best-ranked part of the ready pool, so quality rules and taste ordering stay in force.
"""
import re
import sys
import threading
from pathlib import Path

import numpy as np

FAMILIES = {
    "breaks":    r"break ?beats?|breaks|drum ?(and|&|n) ?bass|\bdnb\b|\bd&b\b|jungle|liquid funk|neurofunk",
    "techno":    r"techno|industrial|\bacid\b|minimal|\bebm\b|rave",
    "house":     r"house|garage|\bukg\b|afro ?house|tech ?house|deep house",
    "trance":    r"trance|psy|\bgoa\b|uplifting",
    "bass":      r"dubstep|riddim|bass music|\btrap\b|phonk|drift|brazilian funk|\bfunk\b.*\bphonk\b",
    "synth":     r"synth ?wave|retro ?wave|dark ?synth|outrun|cyberpunk|\b80s\b|vaporwave",
    "cinematic": r"cinematic|orchestra|\bepic\b|soundtrack|\btrailer\b|\bscore\b|hans zimmer|hybrid",
    "rock":      r"\brock\b|metal|djent|guitar|post-?rock|math ?rock|\bpunk\b",
    "hiphop":    r"hip ?-?hop|boom ?bap|\bbeats?\b|\bdrill\b|instrumental rap",
    "hard":      r"hardstyle|hardcore|gabber|frenchcore|\bhard dance\b",
    "groove":    r"\bjazz|\bfunk(y)?\b|disco|swing|soul",
    "edm":       r"\bedm\b|big ?room|future bass|electro ?house|festival|\bmelodic\b|progressive",
    "world":     r"afro ?beat|latin|reggaeton|amapiano|baile|balkan|oriental|arabic|celtic",
    "ambient":   r"ambient|downtempo|\bidm\b|glitch|electronica|soundscape|space music",
}
_FAM = {k: re.compile(v, re.I) for k, v in FAMILIES.items()}
MODEL = "BAAI/bge-base-en-v1.5"
MODEL_REVISION = "a5beb1e3e68b9ab74eb54cfd186867f64f240e1a"
MODEL_PATH = Path(__file__).resolve().parent / "cache" / "models" / ("bge-base-en-v1.5-" + MODEL_REVISION)
_model, _mlock = [None], threading.Lock()


def families(text):
    return {k for k, rx in _FAM.items() if rx.search(text or "")}


def _text(t, src=""):
    return f"{t.get('artists') or ''} — {t.get('title') or ''} · {src or t.get('source') or ''}"[:300]


def _origin(src):
    """'search_tracks: «breakbeat 2025»' / 'search «q» / Playlist · date' -> the query or playlist part"""
    s = (src or "").split(" · ")[0]
    return s.lower()


def table(con):
    con.execute("create table if not exists temb(videoId text primary key, vec blob)")


def _encode(texts):
    with _mlock:
        if _model[0] is None:
            # In the installed Windows stack, transitive Arrow initialization
            # during sentence_transformers import caused an access violation.
            # Loading its native runtime first passed the real encoding probe.
            if sys.platform == "win32":
                import pyarrow  # noqa: F401
            from sentence_transformers import SentenceTransformer
            _model[0] = SentenceTransformer(str(MODEL_PATH), device="cpu", local_files_only=True)
        return _model[0].encode(texts, batch_size=64, normalize_embeddings=True, show_progress_bar=False)


def vectors(con, items, lock=None, create=True):
    """{videoId: unit vector}; missing ones are computed and stored (items: dicts with videoId/title/artists/source)"""
    table(con)
    ids = [t["videoId"] for t in items]
    have = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        q = "select videoId, vec from temb where videoId in (%s)" % ",".join("?" * len(part))
        have.update({v: np.frombuffer(b, dtype=np.float16).astype(np.float32) for v, b in con.execute(q, part)})
    miss = [t for t in items if t["videoId"] not in have]
    if miss and create:
        vecs = _encode([_text(t) for t in miss])
        rows = [(t["videoId"], v.astype(np.float16).tobytes()) for t, v in zip(miss, vecs)]
        if lock:
            with lock:
                con.executemany("insert or replace into temb values(?,?)", rows); con.commit()
        else:
            con.executemany("insert or replace into temb values(?,?)", rows); con.commit()
        have.update({t["videoId"]: v for t, v in zip(miss, vecs)})
    return have


def prepare_missing(con, items, limit, lock=None):
    """Encode a batch of new candidates without decoding cached vectors."""
    table(con)
    cached = {row[0] for row in con.execute("select videoId from temb")}
    pending = [t for t in items if t["videoId"] not in cached][:limit]
    return len(vectors(con, pending, lock)) if pending else 0


def _dist(a, b, va, vb):
    """0 = same kind of track, 1 = fundamentally different"""
    fa, fb = a["_fam"], b["_fam"]
    if fa and fb:
        fam = 1 - len(fa & fb) / len(fa | fb)
    else:
        fam = 0.5  # style unknown for one of them: let the embedding decide
    emb = float(np.clip((1 - float(va @ vb)) / 0.5, 0, 1)) if va is not None and vb is not None else 0.5
    org = 0.0 if _origin(a.get("source")) == _origin(b.get("source")) else 1.0
    art = 0.0 if _a0(a) == _a0(b) else 1.0
    return 0.45 * fam + 0.35 * emb + 0.12 * org + 0.08 * art


def _a0(t):
    return (t.get("artists") or "").split(",")[0].strip().lower()


def probe_distances(con, tracks, anchor, lock):
    """Cache distances for immediate choices among interchangeable prepared files."""
    import intro
    import jev_mood

    references = [*tracks, *([anchor] if anchor else [])]
    items = [dict(t, _fam=families(_text(t))) for t in references]
    ids = [t['videoId'] for t in items]
    vectors_by_id = vectors(con, items, lock, create=False)
    sound = intro.openings(con, ids)
    moods = jev_mood.profiles(con, ids)
    distances = {}
    for a in items[:len(tracks)]:
        aid = a['videoId']
        against = {}
        for b in items:
            bid = b['videoId']
            if bid != aid:
                distance = _dist(a, b, vectors_by_id.get(aid), vectors_by_id.get(bid))
                if aid in sound and bid in sound:
                    acoustic = min(1., float(np.mean(np.abs(sound[aid] - sound[bid]))) / .25)
                    distance = .65 * distance + .35 * acoustic
                first, second = moods.get(aid, {}), moods.get(bid, {})
                shared = first.keys() & second.keys()
                if shared:
                    different = sum(first[axis][0] != second[axis][0] for axis in shared) / len(shared)
                    distance = .9 * distance + .1 * different
                against[bid] = round(distance, 5)
        distances[aid] = against
    return distances


def pick(con, cands, avoid, n, near=None, lock=None, top=400, rank_w=0.12):
    """The owner: "тикток/тиндер в мире музыки": swipe (Alt+X) -> something fundamentally different at once;
    heard to the end / 👍 -> more like that one. cands: ranked ready tracks (best first, with 'source');
    avoid: skipped tracks, newest first; near: the track that hooked him (or None)."""
    cands = cands[:top]
    if (not avoid and not near) or not cands:
        return cands[:n]
    anchors = avoid + ([near] if near else [])
    for t in cands + anchors:
        t["_fam"] = families(_text(t))
    vec = vectors(con, cands + anchors, lock)
    D = lambda a, b: _dist(a, b, vec.get(a["videoId"]), vec.get(b["videoId"]))
    bad_art = {_a0(a) for a in avoid}
    w = [1.0, 0.6, 0.35][:len(avoid)]
    scored = []
    for r, c in enumerate(cands):
        if _a0(c) in bad_art or (near and c["videoId"] == near["videoId"]):
            continue
        if avoid:
            d = sum(wi * D(c, a) for wi, a in zip(w, avoid)) / sum(w)
            far = min(d, D(c, avoid[0]) + 0.1)  # never close to the one just skipped
        else:
            far = 0.5
        s_ = 0.7 * (1 - D(c, near)) + 0.3 * far if near else far
        scored.append((s_ - rank_w * r / len(cands), r, c))
    scored.sort(key=lambda x: -x[0])
    pool, out = scored[:60], []
    spread = 0.1 if near else 0.25   # near: a run of similar is the point; away: also vary among themselves
    while pool and len(out) < n:
        best = max(pool, key=lambda s: s[0] - spread * max([1 - D(s[2], o) for o in out] or [0]))
        pool.remove(best)
        out.append(best[2])
    for t in out:
        t.pop("_fam", None)
        fam = ", ".join(sorted(families(_text(t)))) or "по смыслу"
        t["why_pick"] = (f"похоже на «{near.get('title')}»: {fam}" if near else f"другое: {fam}")
    return out


def away(con, cands, avoid, n, lock=None, **kw):
    return pick(con, cands, avoid, n, None, lock, **kw)
