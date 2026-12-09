"""Freeze a bounded real-catalogue Jeff comparison without writing the live DB.

Run with the player interpreter, then evaluate the generated private cases with
the isolated Jeff interpreter and dev/jeff_trial.py --input ... --output ... .
Mood requirements are counterfactual test scenarios, not inferred user moods.
"""

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import catalog
import jev_mood
import local_audio
import music
import play_queue
import retention
from jeff_trial import CASES


def prepare():
    cache = ROOT / "cache/jeff-trial"
    live = sqlite3.connect((ROOT / "cache/music.sqlite").as_uri() + "?mode=ro", uri=True)
    snapshot = sqlite3.connect(":memory:")
    try:
        live.backup(snapshot)
    finally:
        live.close()
    try:
        qualified = music.pool_ready(snapshot)
        ready = local_audio.ready_tracks(snapshot, qualified)
        ready.extend(local_audio.library_tracks(snapshot, n=125, exclude={t["videoId"] for t in ready}))
        by_id = {t["videoId"]: t for t in ready}
        sources = dict(snapshot.execute("select videoId,source from pool"))
        for vid, track in by_id.items():
            track["source"] = sources.get(vid, "")
        plan = play_queue.policy(snapshot)
        profile = play_queue.trust_profile(snapshot, time.time(), plan["queue_target"], len(by_id), len(qualified))
        baseline = retention.pick(snapshot, list(by_id.values()), len(by_id), top=len(by_id),
                                  sampling=False, trust=profile["selection_trust"] / 100,
                                  probe_moments=plan["rapid_skipping"])

        def evidence(track):
            state = jev_mood._state(snapshot, track["videoId"], track.get("title", ""), track.get("artists", ""))
            # Title/artist knowledge is not evidence of sound. Neither is a cached
            # Jev prediction an independent reference label for this comparison.
            state.pop("title", None)
            state.pop("artist", None)
            return state

        states = {t["videoId"]: evidence(t) for t in baseline}
        likes = []
        for vid, title, artists in snapshot.execute("select videoId,title,artists from liked order by at desc"):
            state = evidence(dict(videoId=vid, title=title or "", artists=artists or ""))
            if state.get("genre_and_tags") and state not in likes:
                likes.append(state)
            if len(likes) == 4:
                break

        chosen = baseline[:3]
        seen = {t["videoId"] for t in chosen}
        strata = set()
        for t in baseline[3:]:
            state = states[t["videoId"]]
            key = (catalog.player_identity(t["videoId"])[0], state.get("genre_and_tags", ""))
            if key not in strata:
                chosen.append(t)
                seen.add(t["videoId"])
                strata.add(key)
            if len(chosen) == 12:
                break
        for t in baseline:
            if len(chosen) >= 12:
                break
            if t["videoId"] not in seen:
                chosen.append(t)
                seen.add(t["videoId"])
        assert len(chosen) >= 3, "Need at least three available candidates"
        rules = {
            "quiet": "The candidate's described musical style is calm, gentle and low-intensity, suitable for a quiet focus session.",
            "driving": "The candidate's described musical style is forceful, rhythmically driving and high-intensity, suitable for an energetic work session.",
            "taste": "The candidate shares a described musical style with at least one of the provided explicit liked examples. Judge only supported stylistic overlap, not whether its title or artist is familiar.",
        }
        suffix = (" Judge only explicit musical genre, tags or sound descriptions. Titles and artist names were omitted. "
                  "Acoustic level/spectral deltas alone do not establish tempo, harmony or emotional mood. "
                  "Insufficient musical evidence leaves this undecidable; do not guess from missing evidence.")
        cases, identities = [], []
        for i, track in enumerate(chosen):
            name = f"candidate_{i:02d}"
            state = states[track["videoId"]]
            identities.append(dict(index=name, track=track, evidence=state))
            for axis, rule in rules.items():
                item = {"candidate": state}
                if axis == "taste":
                    item["liked_examples"] = likes
                cases.append(dict(name=name + ":" + axis, requirement=rule + suffix,
                                  item=json.dumps(item, ensure_ascii=False)))
        # Retain independent known cases while exercising the input-file path.
        cases.extend(dict(name="control:" + name, requirement=rule, item=item, expected=expected)
                     for name, rule, item, expected in CASES)
        data = json.dumps({"cases": cases}, indent=2).encode("utf-8")
        (cache / "candidate-input.json").write_bytes(data)
        manifest = dict(created_at=time.time(), selected=identities, liked_examples=likes,
                        baseline_order=[t["videoId"] for t in baseline], profile=profile,
                        eligible_ready=len(baseline), qualified_pool=len(qualified),
                        input_sha256=hashlib.sha256(data).hexdigest(),
                        boundary="Offline shadow comparison; deterministic ranking only, no queue admission/current-track counterfactual. No actual mood or enjoyment labels.")
        (cache / "private-candidates.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(dict(eligible_ready=len(baseline), sample=len(chosen), liked_examples=len(likes),
                              with_genre=sum(bool(states[t["videoId"]].get("genre_and_tags")) for t in chosen),
                              cases=len(cases), live_db="read-only snapshot")))
    finally:
        snapshot.close()


if __name__ == "__main__":
    prepare()
