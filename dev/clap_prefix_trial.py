"""Offline padding-sensitivity probe for local music openings; no live writes.

Run: python -B dev/clap_prefix_trial.py --limit 128
Results and private identities stay in ignored cache/clap-prefix-trial/.
Finite vectors and stable neighbors do not establish listener preference.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from clap_trial import MODEL, REVISION, ROOT

PREFIXES = (.12, .25, .5, 1., 2., 4., 8.)
PADDINGS = ("repeatpad", "pad")
RATE = 48000


def prepare(limit):
    """Materialize existing inexpensive signatures; no Torch/model dependency."""
    import sys
    sys.path.insert(0, str(ROOT))
    import intro
    import numpy as np
    cache = ROOT / "cache/clap-prefix-trial"
    cache.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect((ROOT / "cache/music.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute("select videoId,path from local_audio where state='ready' order by retained desc,videoId").fetchall()
    finally:
        con.close()
    seen, vectors, identities, skipped = set(), [], [], []
    started = time.perf_counter()
    for identity, name in rows:
        path = Path(name)
        if not path.is_file():
            skipped.append({"videoId": identity, "reason": "missing file"})
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        decoded = subprocess.run([
            str(ROOT.parent.parent / "tools/ffmpeg/bin/ffmpeg.exe"),
            "-nostdin", "-v", "error", "-i", str(path), "-t", "8", "-vn",
            "-ac", "1", "-ar", str(intro.RATE), "-f", "f32le", "pipe:1",
        ], capture_output=True, check=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        vector = intro.signature(np.frombuffer(decoded.stdout, dtype="<f4"))
        if vector is None or not np.isfinite(vector).all():
            skipped.append({"videoId": identity, "reason": "invalid opening"})
            continue
        vectors.append(vector)
        identities.append({"videoId": identity, "file_sha256": digest,
            "decoded_opening_sha256": hashlib.sha256(decoded.stdout).hexdigest()})
        print(f"Prepared {len(vectors)}/{min(limit, len(rows))}", flush=True)
        if len(vectors) == limit:
            break
    if not vectors:
        raise RuntimeError("No valid ready openings")
    vectors = np.asarray(vectors, dtype=np.float32)
    np.savez_compressed(cache / "acoustic-prefixes.npz", vectors=vectors)
    identities_path = cache / "private-acoustic-identities.json"
    identities_path.write_text(json.dumps(identities, indent=2), encoding="utf-8")
    report = {"schema_version": 1, "count": len(vectors), "shape": list(vectors.shape),
        "signature_version": intro.VERSION, "prefix_seconds": intro.PREFIXES,
        "sample_rate": intro.RATE, "seconds": time.perf_counter() - started,
        "source_sha256": hashlib.sha256(Path(intro.__file__).read_bytes()).hexdigest(),
        "vectors_sha256": hashlib.sha256((cache / "acoustic-prefixes.npz").read_bytes()).hexdigest(),
        "identities_sha256": hashlib.sha256(identities_path.read_bytes()).hexdigest(),
        "skipped": skipped, "boundary": "Existing acoustic signatures, not CLAP embeddings; read-only live DB; no selector change. Offline decoded prefixes, not causal streaming features."}
    (cache / "acoustic-result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)


def run(limit):
    cache = ROOT / "cache/clap-prefix-trial"
    cache.mkdir(parents=True, exist_ok=True)
    for key, value in {
        "HF_HOME": str(ROOT / "cache/huggingface"),
        "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1", "TOKENIZERS_PARALLELISM": "false",
        "OMP_NUM_THREADS": "2",
    }.items():
        os.environ[key] = value
    print("Importing cached model dependencies", flush=True)
    import numpy as np
    import torch
    import transformers
    from transformers import ClapModel, ClapProcessor
    import transformers.models.clap.feature_extraction_clap as extraction

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable; no silent CPU fallback")
    torch.set_num_threads(2)
    con = sqlite3.connect((ROOT / "cache/music.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute("""select videoId,path from local_audio
            where state='ready' order by retained desc,videoId""").fetchall()
    finally:
        con.close()
    selected, seen = [], set()
    for identity, name in rows:
        path = Path(name)
        if not path.is_file():
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest not in seen:
            seen.add(digest)
            selected.append((identity, path, digest))
        if len(selected) == limit:
            break
    if len(selected) < 3:
        raise RuntimeError("Need at least three distinct ready local files")
    print(f"Loading offline CLAP for {len(selected)} files", flush=True)
    start = time.perf_counter()
    processor = ClapProcessor.from_pretrained(MODEL, revision=REVISION, token=False, local_files_only=True)
    model = ClapModel.from_pretrained(MODEL, revision=REVISION, token=False, local_files_only=True).eval().to("cuda")
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    torch.cuda.reset_peak_memory_stats()
    timings, vectors, identities, skipped = [], [], [], []
    first_audio = None

    def embed(audio, padding):
        np.random.seed(0)
        inputs = processor(audios=audio, sampling_rate=RATE, padding=padding, return_tensors="pt")
        with torch.inference_mode():
            vector = model.get_audio_features(**{k: v.to("cuda") for k, v in inputs.items()})
        torch.cuda.synchronize()
        vector = vector.float().cpu().numpy()[0]
        norm = np.linalg.norm(vector)
        if not np.isfinite(vector).all() or not np.isfinite(norm) or norm <= 0:
            raise RuntimeError("Invalid embedding")
        return vector / norm

    for index, (identity, path, digest) in enumerate(selected):
        decoded = subprocess.run([
            str(ROOT.parent.parent / "tools/ffmpeg/bin/ffmpeg.exe"),
            "-nostdin", "-v", "error", "-i", str(path), "-t", "8", "-vn",
            "-ac", "1", "-ar", str(RATE), "-f", "f32le", "pipe:1",
        ], capture_output=True, check=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        audio = np.frombuffer(decoded.stdout, dtype="<f4").copy()
        if len(audio) < 8 * RATE or not np.isfinite(audio).all():
            skipped.append({"videoId": identity, "reason": "short or nonfinite opening"})
            continue
        if first_audio is None:
            first_audio = audio
        track = []
        for padding in PADDINGS:
            windows = []
            for seconds in PREFIXES:
                start = time.perf_counter()
                windows.append(embed(audio[:round(seconds * RATE)], padding))
                timings.append(time.perf_counter() - start)
            track.append(windows)
        vectors.append(track)
        identities.append({"videoId": identity, "file_sha256": digest,
                           "decoded_opening_sha256": hashlib.sha256(decoded.stdout).hexdigest()})
        print(f"Processed {index + 1}/{len(selected)}", flush=True)
    if len(vectors) < 3:
        raise RuntimeError("Too few complete openings")
    vectors = np.asarray(vectors, dtype=np.float32)
    repeated = embed(first_audio[:round(PREFIXES[0] * RATE)], PADDINGS[0])
    repeat_cosine = float(vectors[0, 0, 0] @ repeated)
    if repeat_cosine < .999:
        raise RuntimeError("Repeated input changed")

    def neighbors(features):
        similarity = features @ features.T
        np.fill_diagonal(similarity, -np.inf)
        return np.argsort(-similarity, axis=1, kind="stable")[:, :min(3, len(features) - 1)]

    def overlap(left, right):
        return float(np.mean([len(set(a) & set(b)) / len(a) for a, b in zip(left, right)]))

    sensitivity = []
    for i, seconds in enumerate(PREFIXES):
        cosine = np.sum(vectors[:, 0, i] * vectors[:, 1, i], axis=1)
        repeat_neighbors = neighbors(vectors[:, 0, i])
        pad_neighbors = neighbors(vectors[:, 1, i])
        sensitivity.append({"seconds": seconds,
            "padding_cosine_min": float(cosine.min()),
            "padding_cosine_median": float(np.median(cosine)),
            "padding_top3_overlap": overlap(repeat_neighbors, pad_neighbors),
            "repeatpad_top3_overlap_with_8s": overlap(repeat_neighbors, neighbors(vectors[:, 0, -1])),
        })
    report = {
        "model": MODEL, "revision": REVISION, "schema_version": 1,
        "device": torch.cuda.get_device_name(), "torch": torch.__version__,
        "transformers": transformers.__version__, "count": len(vectors),
        "prefix_seconds": PREFIXES, "paddings": PADDINGS, "sample_rate": RATE,
        "feature_extractor_sha256": hashlib.sha256(Path(extraction.__file__).read_bytes()).hexdigest(),
        "default_padding": processor.feature_extractor.padding,
        "model_window_seconds": processor.feature_extractor.nb_max_samples / RATE,
        "load_seconds": load_seconds, "first_embedding_seconds": timings[0],
        "warm_median_seconds": float(np.median(timings[1:])),
        "all_embedding_seconds": sum(timings), "repeat_cosine": repeat_cosine,
        "peak_allocated_MiB": torch.cuda.max_memory_allocated() / 2**20,
        "peak_reserved_MiB": torch.cuda.max_memory_reserved() / 2**20,
        "sensitivity": sensitivity, "skipped": skipped,
        "listener_acceptance": "unmeasured",
        "boundary": "Offline shadow probe; read-only live DB; no selector change. Prefixes cut from an eight-second offline decode, not a causal streaming decoder. Padding comparison has no quality ground truth.",
    }
    np.savez_compressed(cache / "embeddings.npz", vectors=vectors)
    (cache / "private-identities.json").write_text(json.dumps(identities, indent=2), encoding="utf-8")
    report["vectors_sha256"] = hashlib.sha256((cache / "embeddings.npz").read_bytes()).hexdigest()
    report["identities_sha256"] = hashlib.sha256((cache / "private-identities.json").read_bytes()).hexdigest()
    (cache / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=12, metavar="3..256")
    parser.add_argument("--prepare-only", action="store_true", help="Cache existing acoustic prefixes without Torch or model inference")
    args = parser.parse_args()
    if not 3 <= args.limit <= 256:
        parser.error("--limit must be between 3 and 256")
    if args.prepare_only:
        prepare(args.limit)
    else:
        run(args.limit)
