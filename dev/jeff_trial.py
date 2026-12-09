"""Run the pinned firelex Jeff trial in its isolated Python 3.13 environment.

Requires cache/jeff-trial/source.json and weights.json from the documented setup.
Inputs/results stay local; no model API, live DB writes or persistent server.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import time

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "cache/jeff-trial"
QUIET = "The track's musical character is calm and its energy is low."
TASTE = "The track's musical genre is techno."
CALM = "Genre: ambient. Musical character: calm and soothing. Energy: low. Vocals: none."
TECHNO = "Genre: techno. Musical character: aggressive and driving. Energy: high. Vocals: none."
CASES = [
    ("quiet_match", QUIET, CALM, "pass"),
    ("quiet_mismatch", QUIET, TECHNO, "fail"),
    ("quiet_unknown", QUIET, "Only a track title and artist are known. No musical evidence is available.", "unclear"),
    ("taste_match", TASTE, TECHNO, "pass"),
    ("taste_mismatch", TASTE, CALM, "fail"),
]


def run(input_path=None, output_path=None):
    os.environ["HF_HOME"] = str(ROOT / "cache/huggingface")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(CACHE / "torchinductor")
    os.environ["TRITON_CACHE_DIR"] = str(CACHE / "triton")
    import torch
    import jeff

    torch.set_num_threads(2)
    assert torch.cuda.is_available(), "This experiment must run on the NVIDIA GPU"
    weights = json.loads((CACHE / "weights.json").read_text())
    source = json.loads((CACHE / "source.json").read_text())
    cases = CASES
    input_hash = None
    if input_path is not None:
        data = Path(input_path).read_bytes()
        input_hash = hashlib.sha256(data).hexdigest()
        entries = json.loads(data)["cases"]
        cases = [(e["name"], e["requirement"], e["item"], e.get("expected")) for e in entries]
        assert 1 <= len(cases) <= 60, "Keep this trial bounded"
    output_path = Path(output_path) if output_path is not None else CACHE / "result.json"
    assert output_path.resolve().is_relative_to(CACHE.resolve()), "Results belong in the private trial cache"
    start = time.perf_counter()
    torch.cuda.reset_peak_memory_stats()
    # Explicit standard PyTorch backend, still on CUDA. No Triton fast-path fallback.
    client = jeff.Jeff.local(["satisfies"], backend="torch",
                             base=Path(weights["base"]["path"]),
                             paths={"satisfies": Path(weights["satisfies"]["path"])})
    torch.cuda.synchronize()
    device = next(client.engine.model.parameters()).device
    assert device.type == "cuda", str(device)
    load_seconds = time.perf_counter() - start
    print(f"Jeff loaded on {device} in {load_seconds:.3f}s", flush=True)
    functions = {}
    for requirement in dict.fromkeys(c[1] for c in cases):
        functions[requirement] = client.function("jeff.reasoning.satisfies.satisfies", context={
            "context": {"organisation": "Music That Works", "checker": "synthetic local trial",
                        "kind": "track description", "date": "2026-11-30"},
            "requirement": requirement,
        })
    observations = []
    for round_number in range(2):
        for name, requirement, description, expected in cases:
            start = time.perf_counter()
            decision = functions[requirement]({"item": description})
            torch.cuda.synchronize()
            seconds = time.perf_counter() - start
            result = decision.to_json()
            probabilities = result["probabilities"]
            assert probabilities and all(math.isfinite(p) and 0 <= p <= 1 for p in probabilities.values())
            assert abs(sum(probabilities.values()) - 1) < .002
            observations.append(dict(case=name, round=round_number, expected=expected,
                                     seconds=seconds, decision=result))
            print(json.dumps({"case": name, "round": round_number, "expected": expected,
                              "value": result["value"], "confidence": result["confidence"],
                              "abstained": result["abstained"], "seconds": seconds}), flush=True)
    report = dict(
        source_revision=source["revision"], weights=weights,
        device=torch.cuda.get_device_name(), tensor_device=str(device), backend=client.engine.backend,
        torch=torch.__version__, load_seconds=load_seconds,
        warm_median_seconds=statistics.median(o["seconds"] for o in observations[len(cases):]),
        peak_allocated_MiB=torch.cuda.max_memory_allocated() / 2**20,
        peak_reserved_MiB=torch.cuda.max_memory_reserved() / 2**20,
        observations=observations,
        sanity_correct=sum(o["expected"] == o["decision"]["value"] for o in observations[:len(cases)] if o["expected"] is not None),
        sanity_total=sum(c[3] is not None for c in cases), input_sha256=input_hash,
        boundary="Read-only offline probe; no musical enjoyment labels or live selector integration. Adapter calibration is not validated on music.",
    )
    output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Saved local Jeff receipt; process exit releases its model.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Private prepared candidate cases")
    parser.add_argument("--output", type=Path, help="Receipt path inside cache/jeff-trial")
    args = parser.parse_args()
    run(args.input, args.output)
