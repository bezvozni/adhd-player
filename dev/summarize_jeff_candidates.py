"""Audit a frozen private Jeff comparison; never applies a score to the player."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "cache/jeff-trial"


def summarize():
    manifest = json.loads((CACHE / "private-candidates.json").read_text())
    result = json.loads((CACHE / "candidate-result.json").read_text())
    digest = hashlib.sha256((CACHE / "candidate-input.json").read_bytes()).hexdigest()
    assert manifest["input_sha256"] == result["input_sha256"] == digest, "Comparison inputs changed"
    first = [o for o in result["observations"] if o["round"] == 0 and not o["case"].startswith("control:")]
    repeats = {o["case"]: o for o in result["observations"] if o["round"] == 1}
    differences = sum(o["decision"]["probabilities"] != repeats[o["case"]]["decision"]["probabilities"] for o in first)
    original = {vid: i for i, vid in enumerate(manifest["baseline_order"])}
    names = {t["index"]: original[t["track"]["videoId"]] for t in manifest["selected"]}
    baseline = sorted(names, key=names.get)
    report = dict(
        input_sha256=digest, eligible_ready=manifest["eligible_ready"], sample=len(names),
        with_genre=sum(bool(t["evidence"].get("genre_and_tags")) for t in manifest["selected"]),
        controls=[result["sanity_correct"], result["sanity_total"]], repeat_differences=differences,
        load_seconds=result["load_seconds"], peak_allocated_MiB=result["peak_allocated_MiB"],
        peak_reserved_MiB=result["peak_reserved_MiB"], by_axis={},
        boundary="No real mood/enjoyment labels. Promotion-only audit uses SDK abstention, not music-domain calibration. No live ranking change.",
    )
    for axis in ["quiet", "driving", "taste"]:
        rows = [o for o in first if o["case"].endswith(":" + axis)]
        passes = {o["case"].split(":")[0]: o["decision"]["probabilities"].get("pass", 0)
                  for o in rows if o["decision"]["value"] == "pass" and not o["decision"]["abstained"]}
        # A shadow safety boundary: an uncertain/unclear label cannot promote a
        # track simply because it carries a high confidence in being unclear.
        order = sorted(baseline, key=lambda name: (name not in passes, -passes.get(name, 0), names[name]))
        assert set(order) == set(baseline)
        if not passes:
            assert order == baseline
        report["by_axis"][axis] = dict(
            labels=dict(Counter(o["decision"]["value"] for o in rows)),
            abstained=sum(o["decision"]["abstained"] for o in rows), accepted_positive=len(passes),
            promoted_order=order, baseline_unchanged=order == baseline,
            median_warm_ms=round(statistics.median(repeats[o["case"]]["seconds"] for o in rows) * 1000, 2),
        )
    (CACHE / "candidate-summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    summarize()
