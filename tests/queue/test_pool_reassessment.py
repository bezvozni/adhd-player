"""Issue #160: verdict() stores its early decisions, so the pool reassessment moves on to the tracks behind them.
Issue #254: rows verdict() leaves unsettled do not stop it either: the walk resumes after the last row judged."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import music
import worker
from rules import Assessment, modernity, vocal
from tests.paths import ROOT

UGC, ATV = "MUSIC_VIDEO_TYPE_UGC", "MUSIC_VIDEO_TYPE_ATV"


class PoolReassessmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="test-", dir=ROOT / "cache")
        self.addCleanup(tmp.cleanup)
        self.assessed = []
        for target, name, value in (
                (music, "DB", str(Path(tmp.name) / "music.sqlite")),
                (music, "_dis_cache", dict(at=0.0, ids=set(), titles=set(), pairs=set())),
                (music, "AUDIO", False),
                (music, "preparation_allowed", lambda: True),
                (worker, "_reassess_after", [0]),
                (modernity, "assess", lambda con, t: self.assessed.append(t["videoId"]) or Assessment(.9, ["fixture modern"])),
                (vocal, "assess", lambda con, t, source="": Assessment(.1, ["fixture instrumental"]))):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        network = patch("urllib.request.urlopen", side_effect=AssertionError("no network in tests"))
        network.start()
        self.addCleanup(network.stop)
        self.con = music.db()
        self.addCleanup(self.con.close)

    def stored(self, vid):
        return self.con.execute("select verdict, reason, modern_score from tracks where videoId=?", (vid,)).fetchone()

    def test_early_decisions_are_stored(self):
        self.con.execute("insert into disliked(videoId,title,artists,at) values('yt-gone','Gone','Someone','now')")
        self.con.commit()
        cases = {
            "disliked": {"videoId": "yt-gone", "title": "Gone", "videoType": ATV},
            "ugc": {"videoId": "yt-upload", "title": "Upload", "videoType": UGC},
            "farm": {"videoId": "yt-farm", "title": "Night Run", "videoType": ATV, "artists": [{"name": "Coding Beats"}]},
        }
        for expected, track in cases.items():
            with self.subTest(expected):
                track = {"artists": [{"name": "Someone"}], **track}
                out, why = music.verdict(self.con, track)
                self.assertEqual(out, expected)
                self.assertEqual(self.stored(track["videoId"]), (expected, why, None))
        self.assertEqual(self.assessed, [])

    def test_calm_or_cover_verdict_stays_when_the_track_is_decided_early(self):
        self.con.execute("insert into tracks(videoId,title,artists,verdict,reason) "
                         "values('yt-cover','Old Song','Someone','cover','older song')")
        self.con.commit()
        out, _ = music.verdict(self.con, {"videoId": "yt-cover", "title": "Old Song", "videoType": UGC,
                                          "artists": [{"name": "Someone"}]})
        self.assertEqual(out, "ugc")
        self.assertEqual(self.stored("yt-cover")[0], "cover")

    def pool(self, rows):
        for vid, title, artists, vtype, stored in rows:
            self.con.execute("insert into tracks(videoId,title,artists,vtype,verdict) values(?,?,?,?,?)",
                             (vid, title, artists, vtype, stored))
            self.con.execute("insert into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),'fixture')",
                             (vid, title, artists))
        self.con.commit()

    def test_reassessment_reaches_a_track_behind_sixty_rows_it_cannot_settle(self):
        # TikTok sounds with no stored reference: verdict() answers 'unknown' and stores nothing, every time
        self.pool([(f"tt:{i:02d}", f"Sound {i}", "Someone", "TIKTOK", None) for i in range(60)]
                  + [("zz-official", "Official Release", "Someone", ATV, None)])
        self.assertEqual(worker.reassess_pool(self.con), 60)
        self.assertEqual(self.assessed, [])
        self.assertEqual(worker.reassess_pool(self.con), 1)
        self.assertEqual(self.assessed, ["zz-official"])
        self.assertEqual(self.stored("zz-official")[2], .9)
        self.assertEqual(worker.reassess_pool(self.con), 60)   # after the last row the walk starts again
        self.assertEqual(self.assessed, ["zz-official"])

    def test_a_walk_paused_for_the_page_goes_on_from_the_last_row_judged(self):
        self.pool([(f"tt:{i:02d}", f"Sound {i}", "Someone", "TIKTOK", None) for i in range(3)]
                  + [("zz-official", "Official Release", "Someone", ATV, None)])
        with patch.object(music, "preparation_allowed", side_effect=[True, True, False]):
            self.assertEqual(worker.reassess_pool(self.con), 2)
        self.assertEqual(worker.reassess_pool(self.con, limit=2), 2)
        self.assertEqual(self.assessed, ["zz-official"])

    def test_calm_and_cover_tracks_are_not_judged_again(self):
        self.pool([(f"pool-{i:02d}", f"Track {i}", "Someone", UGC, ("calm", "cover")[i % 2]) for i in range(60)]
                  + [("zz-official", "Official Release", "Someone", ATV, None)])
        with patch.object(music, "verdict", wraps=music.verdict) as judge:
            self.assertEqual(worker.reassess_pool(self.con), 1)
        self.assertEqual([c.args[1]["videoId"] for c in judge.call_args_list], ["zz-official"])
        self.assertEqual(self.stored("pool-00")[0], "calm")

    def test_reassessment_reaches_a_track_behind_sixty_early_decisions(self):
        rows = []
        for i in range(60):   # 20 disliked, 20 user uploads, 20 from a content farm, then one official release
            kind = ("disliked", "ugc", "farm")[i // 20]
            rows.append((f"pool-{i:02d}", f"Track {i}", "Coding Beats" if kind == "farm" else "Someone",
                         UGC if kind == "ugc" else ATV))
            if kind == "disliked":
                self.con.execute("insert into disliked(videoId,title,artists,at) values(?,?,?,'now')", rows[-1][:3])
        rows.append(("zz-official", "Official Release", "Someone", ATV))
        for vid, title, artists, vtype in rows:
            self.con.execute("insert into tracks(videoId,title,artists,vtype) values(?,?,?,?)", (vid, title, artists, vtype))
            self.con.execute("insert into pool(videoId,title,artists,added_at,source) values(?,?,?,datetime('now'),'fixture')",
                             (vid, title, artists))
        self.con.commit()

        self.assertEqual(worker.reassess_pool(self.con), 60)
        self.assertEqual(self.assessed, [])
        self.assertEqual(self.stored("pool-00")[0], "disliked")
        self.assertEqual(self.stored("pool-20")[0], "ugc")
        self.assertEqual(self.stored("pool-40")[0], "farm")

        self.assertEqual(worker.reassess_pool(self.con), 1)
        self.assertEqual(self.assessed, ["zz-official"])
        self.assertEqual(self.stored("zz-official")[0], "ok")
        self.assertEqual(self.stored("zz-official")[2], .9)

        self.assertEqual(worker.reassess_pool(self.con), 0)   # nothing is taken again


if __name__ == "__main__":
    unittest.main()
