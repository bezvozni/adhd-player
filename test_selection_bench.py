"""Synthetic offline unit tests for selection.bench (M64)."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import numpy as np

from selection import bench


def _make_db(path: Path):
    con = sqlite3.connect(path)
    con.executescript("""
        create table plays(
            id integer primary key autoincrement,
            videoId text, title text, artists text,
            outcome text, at text, reward real, bet_score real
        );
        create table pool(videoId text primary key, title text, artists text, source text);
        create table sources(source_id text primary key, platform text, kind text, key text, title text);
        create table track_sources(videoId text, source_id text, primary key(videoId, source_id));
        create table temb(videoId text primary key, vec blob);
        create table intro_track(videoId text primary key, audio_key text);
        create table intro_signature(audio_key text, version integer, features blob);
        create table jev_mood(videoId text, recipe text, status text, mood text, energy text);
    """)
    con.commit()
    return con


class SelectionBenchTests(unittest.TestCase):
    def test_chronological_replay_has_zero_future_leakage(self):
        rng = np.random.default_rng(7)
        events_a = []
        for i in range(40):
            vec = rng.normal(size=8).astype(np.float32)
            events_a.append(bench.PlayEvent(
                play_id=i + 1, at=f"2026-12-01 10:{i:02d}:00", ts=1000.0 + i * 60,
                video_id=f"vid{i:03d}", title=f"Track {i}", artist=f"art{i % 4}",
                platform="youtube", reward=1.0 if i % 2 == 0 else -1.0, bet_score=0.0,
                sources=[(f"s{i % 3}", "playlist", f"PL {i % 3}")],
                temb=vec / np.linalg.norm(vec),
            ))
        # Flip ALL rewards from index 25 onward; predictions for indices 0..24 must be bit-identical.
        events_b = [
            bench.PlayEvent(**{**e.__dict__, "reward": -e.reward if idx >= 25 else e.reward})
            for idx, e in enumerate(events_a)
        ]

        def collect_prefix(events, prefix):
            model = bench.OnlineRidgeCombiner("all", [
                bench.ProvenanceSignal(),
                bench.SessionSignal(),
                bench.VectorKNNSignal("temb", lambda e: e.temb),
            ])
            preds = []
            for e in events[:prefix]:
                preds.append(model.predict(e))
                model.observe(e)
            return preds

        self.assertEqual(collect_prefix(events_a, 25), collect_prefix(events_b, 25))

    def test_provenance_signal_separates_good_and_bad_sources_and_db_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "synthetic.sqlite"
            con = _make_db(db)
            con.execute("insert into sources values('src_good','youtube','playlist','PLG','Good Mix')")
            con.execute("insert into sources values('src_bad','youtube','playlist','PLB','Bad Mix')")
            for i in range(80):
                good = (i % 2 == 0)
                vid = f"yt{i:09d}"
                con.execute("insert into plays(videoId,title,artists,outcome,at,reward,bet_score) values(?,?,?,?,?,?,?)",
                            (vid, f"T{i}", f"Artist{i}", "done" if good else "early",
                             f"2026-12-01 12:{i // 60:02d}:{i % 60:02d}", 1.0 if good else -0.9, 0.0))
                con.execute("insert into track_sources values(?,?)", (vid, "src_good" if good else "src_bad"))
            con.commit()
            con.close()

            before_mtime = os.stat(db).st_mtime_ns
            events = bench.load_history(db)
            after_mtime = os.stat(db).st_mtime_ns
            self.assertEqual(before_mtime, after_mtime)
            self.assertEqual(len(events), 80)

            report = bench.evaluate(events, warmup=10)
            src_metrics = report["metrics"]["source_only"]
            self.assertGreater(src_metrics["auc"], 0.95)
            self.assertGreater(src_metrics["top25_keep"], 90.0)
            self.assertLess(src_metrics["bot25_keep"], 10.0)
            text = bench.format_report(report)
            self.assertIn("source_only", text)
            self.assertIn("Good Mix", text)

    def test_online_ridge_weights_informative_signal_above_noise(self):
        rng = np.random.default_rng(42)

        class NoiseSignal(bench.BasePredictor):
            name = "noise"
            def predict(self, event):
                return float(rng.normal(0, 1))

        events = []
        for i in range(120):
            good = (i % 2 == 0)
            events.append(bench.PlayEvent(
                play_id=i + 1, at=f"2026-12-01 10:{i // 60:02d}:{i % 60:02d}", ts=1000.0 + i * 30,
                video_id=f"v{i:04d}", title=f"T{i}", artist=f"A{i}", platform="youtube",
                reward=1.0 if good else -1.0, bet_score=0.0,
                sources=[("good_pl" if good else "bad_pl", "playlist", "PL")],
            ))
        combiner = bench.OnlineRidgeCombiner("combo", [bench.ProvenanceSignal(), NoiseSignal()], l2=5.0)
        report = bench.evaluate(events, models=[combiner], warmup=20)
        weights = report["weights"]["combo"]
        self.assertGreater(weights["source_only"], abs(weights["noise"]) + 0.3)
        self.assertGreater(report["metrics"]["combo"]["auc"], 0.90)

    def test_session_signal_tracks_within_session_mood_shift(self):
        # First 20 plays in session 1: likes playlist A, skips B.
        # Gap > 30 min -> session 2: likes playlist B, skips A.
        events = []
        for i in range(20):
            a = (i % 2 == 0)
            events.append(bench.PlayEvent(
                play_id=i + 1, at="", ts=1000.0 + i * 30,
                video_id=f"s1_{i}", title="", artist="", platform="youtube",
                reward=1.0 if a else -1.0, bet_score=None,
                sources=[("pl_a" if a else "pl_b", "playlist", "PL")],
            ))
        for i in range(20):
            a = (i % 2 == 0)
            events.append(bench.PlayEvent(
                play_id=21 + i, at="", ts=10000.0 + i * 30,
                video_id=f"s2_{i}", title="", artist="", platform="youtube",
                reward=-1.0 if a else 1.0, bet_score=None,
                sources=[("pl_a" if a else "pl_b", "playlist", "PL")],
            ))
        report = bench.evaluate(events, models=[bench.SessionSignal()], warmup=4)
        self.assertGreater(report["metrics"]["session_affinity"]["auc"], 0.80)
        self.assertGreater(report["metrics"]["session_affinity"]["sess_auc"], 0.80)


if __name__ == "__main__":
    unittest.main()
