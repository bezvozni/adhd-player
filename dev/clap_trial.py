"""Bounded, read-only CLAP experiment; never changes the live player or its DB.

Run from music/: python -B dev/clap_trial.py --limit 12
Model weights download on first run. Audio, identifiers and results stay local.
Results are an engineering probe, not evidence of listener preference.
"""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL = "laion/clap-htsat-unfused"
REVISION = "8fa0f1c6d0433df6e97c127f64b2a1d6c0dcda8a"


def run(limit):
    cache = ROOT / "cache" / "clap-trial"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(ROOT / "cache" / "huggingface")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    os.environ["OMP_NUM_THREADS"] = "2"
    import numpy as np
    import torch
    from transformers import ClapModel, ClapProcessor

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable; this experiment measures the GPU path")
    torch.set_num_threads(2)
    con = sqlite3.connect((ROOT / "cache/music.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        candidates = con.execute("""select a.videoId, a.path, s.features
            from local_audio a join intro_track t on t.videoId=a.videoId
            join intro_signature s on s.audio_key=t.audio_key and s.version=3
            where a.state='ready' order by a.retained desc, a.videoId""").fetchall()
    finally:
        con.close()
    rows, seen = [], set()
    for row in candidates:
        path = Path(row[1])
        if path.is_file() and str(path.resolve()) not in seen:
            seen.add(str(path.resolve()))
            rows.append(row)
        if len(rows) >= limit:
            break
    if len(rows) < 3:
        raise RuntimeError("Need at least three prepared local files with acoustic signatures")

    start = time.perf_counter()
    print("Loading pinned CLAP weights", flush=True)
    processor = ClapProcessor.from_pretrained(MODEL, revision=REVISION, token=False)
    model = ClapModel.from_pretrained(MODEL, revision=REVISION, token=False).eval().to("cuda")
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    torch.cuda.reset_peak_memory_stats()
    vectors, old_vectors, timings = [], [], []
    first_audio = None

    def embed(audio):
        np.random.seed(0)  # deterministic padding/crop for repeatability
        inputs = processor(audios=audio, sampling_rate=48000, return_tensors="pt")
        inputs = {key: value.to("cuda") for key, value in inputs.items()}
        with torch.inference_mode():
            result = model.get_audio_features(**inputs)
        torch.cuda.synchronize()
        result = result.float().cpu().numpy()[0]
        if not np.isfinite(result).all() or np.linalg.norm(result) == 0:
            raise RuntimeError("Invalid CLAP embedding")
        return result / np.linalg.norm(result)

    for index, (_, path, old) in enumerate(rows):
        decoded = subprocess.run([
            str(ROOT.parent.parent / "tools/ffmpeg/bin/ffmpeg.exe"),
            "-nostdin", "-v", "error", "-i", path, "-t", "8", "-vn",
            "-ac", "1", "-ar", "48000", "-f", "f32le", "pipe:1",
        ], capture_output=True, check=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        audio = np.frombuffer(decoded.stdout, dtype="<f4").copy()
        if not len(audio):
            raise RuntimeError("Empty decoded local audio")
        if first_audio is None:
            first_audio = audio
        start = time.perf_counter()
        vectors.append(embed(audio))
        timings.append(time.perf_counter() - start)
        old_vector = np.frombuffer(old, dtype=np.float32).reshape(7, 3, 4)[-1].flatten().copy()
        old_vectors.append(old_vector / max(np.linalg.norm(old_vector), 1e-8))
        print(f"Embedded {index + 1}/{len(rows)} in {timings[-1]:.3f}s", flush=True)

    repeated = embed(first_audio)
    repeat_cosine = float(vectors[0] @ repeated)
    assert repeat_cosine > .999, repeat_cosine
    vectors, old_vectors = np.stack(vectors), np.stack(old_vectors)
    start = time.perf_counter()
    similarity, previous = vectors @ vectors.T, old_vectors @ old_vectors.T
    ranking_ms = (time.perf_counter() - start) * 1000
    def rank(matrix):
        return [int(i) for i in np.argsort(-matrix[0], kind="stable") if i != 0]
    report = {
        "model": MODEL, "revision": REVISION, "device": torch.cuda.get_device_name(),
        "torch": torch.__version__, "count": len(rows), "seconds_per_fragment": 8,
        "load_seconds_including_download": load_seconds,
        "embedding_seconds": timings, "warm_median_seconds": float(np.median(timings[1:])),
        "peak_allocated_MiB": torch.cuda.max_memory_allocated() / 2**20,
        "peak_reserved_MiB": torch.cuda.max_memory_reserved() / 2**20,
        "repeat_cosine": repeat_cosine, "ranking_ms": ranking_ms,
        "anchor_index": 0, "clap_neighbors": rank(similarity), "acoustic_neighbors": rank(previous),
        "similarity": similarity.tolist(), "listener_acceptance": "unmeasured",
        "boundary": "Read-only DB; opening only; no feedback training or live selection change.",
    }
    np.savez_compressed(cache / "embeddings.npz", vectors=vectors, acoustic=old_vectors)
    (cache / "private-identities.json").write_text(json.dumps([r[0] for r in rows]), encoding="utf-8")
    (cache / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=12, choices=range(3, 25))
    parser.add_argument("--offline", action="store_true", help="Use already cached weights without network")
    args = parser.parse_args()
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    run(args.limit)
