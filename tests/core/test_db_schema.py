"""music.db(): a new database gets the full schema, an old one gets every missing column, nothing is lost."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import music
from tests.paths import ROOT

TRACKS = ["videoId", "title", "artists", "album_id", "lyrics_chars", "earliest", "evidence", "voice_active", "verdict",
          "reason", "checked_at", "full_seconds", "full_share", "full_at", "modern_score", "modern_evidence",
          "vocal_score", "vocal_evidence", "vtype", "cover_of", "full_method", "features", "yt_twin", "url"]


def columns(con, table):
    return [r[1] for r in con.execute(f"pragma table_info({table})")]


class Schema(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "cache")
        self.path = Path(self.tmp.name, "music.sqlite")
        patcher = patch.object(music, "DB", str(self.path))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_new_database_has_every_column_in_order(self):
        with closing(music.db()) as con:
            self.assertEqual(columns(con, "tracks"), TRACKS)
            self.assertEqual(columns(con, "artists")[-2:], ["source", "heard_n"])
            self.assertIn("src_pl", columns(con, "pool"))
            for table in ("albums", "seeds", "disliked", "liked", "pool", "plays"):
                self.assertTrue(columns(con, table), table)

    def test_old_database_is_upgraded_without_losing_rows(self):
        with closing(sqlite3.connect(self.path)) as con:
            con.execute("create table tracks(videoId text primary key, title text, artists text, album_id text, "
                        "lyrics_chars integer, earliest integer, evidence text, voice_active real, verdict text, "
                        "reason text, checked_at text, full_seconds real)")   # half of an old upgrade
            con.execute("insert into tracks(videoId, title, full_seconds) values('v1', 'Kept', 12.5)")
            con.commit()
        with closing(music.db()) as con:
            self.assertEqual(sorted(columns(con, "tracks")), sorted(TRACKS))
            self.assertEqual(con.execute("select title, full_seconds, full_share from tracks").fetchall(),
                             [("Kept", 12.5, None)])
        with closing(music.db()) as con:   # opening again changes nothing
            self.assertEqual(sorted(columns(con, "tracks")), sorted(TRACKS))


if __name__ == "__main__":
    unittest.main()
