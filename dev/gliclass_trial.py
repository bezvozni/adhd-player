"""Local CUDA classification sanity check, isolated from the live selector.

Install the optional trial package without changing runtime dependencies:
python -m pip install --no-deps --target cache/gliclass-trial/packages gliclass==0.1.10
Then run: python -B dev/gliclass_trial.py
"""

import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
MODEL = "knowledgator/gliclass-small-v1.0"
REVISION = "21edefaf7951f68c68c505f9139ba536d3b448f7"
CASES = [
    ("Gentle slow soothing ambient music for meditation.", "calm music"),
    ("Aggressive furious distorted guitars with pounding drums.", "aggressive music"),
    ("Happy cheerful upbeat sunny dance music.", "happy music"),
    ("Sad melancholic tearful piano ballad about loss.", "sad music"),
]


def run():
    cache = ROOT / "cache/gliclass-trial"
    sys.path.insert(0, str(cache / "packages"))
    os.environ["HF_HOME"] = str(ROOT / "cache/huggingface")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    import torch
    from transformers import AutoTokenizer
    from gliclass import GLiClassModel, ZeroShotClassificationPipeline
    torch.set_num_threads(2)
    assert torch.cuda.is_available()
    start = time.perf_counter()
    model = GLiClassModel.from_pretrained(MODEL, revision=REVISION, token=False).eval()
    tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=REVISION, token=False)
    pipeline = ZeroShotClassificationPipeline(
        model, tokenizer, classification_type="single-label", device="cuda:0", progress_bar=False)
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - start
    torch.cuda.reset_peak_memory_stats()
    labels = [expected for _, expected in CASES]
    observations = []
    for text, expected in CASES + CASES:
        start = time.perf_counter()
        result = pipeline(text, labels)[0][0]
        torch.cuda.synchronize()
        observations.append(dict(expected=expected, predicted=result["label"],
                                 score=result["score"], seconds=time.perf_counter() - start))
    report = dict(model=MODEL, revision=REVISION, package="gliclass==0.1.10",
                  device=torch.cuda.get_device_name(), load_seconds_including_download=load_seconds,
                  observations=observations,
                  sanity_correct=sum(r["expected"] == r["predicted"] for r in observations[:4]),
                  sanity_total=4, peak_allocated_MiB=torch.cuda.max_memory_allocated() / 2**20,
                  peak_reserved_MiB=torch.cuda.max_memory_reserved() / 2**20,
                  boundary="Four explicit synthetic descriptions, no real music quality or live integration measured.")
    (cache / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    run()
