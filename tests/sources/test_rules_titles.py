"""rules/titles.py: what each title rule keeps out and what it lets through."""
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from rules import titles
from tests.paths import CACHE


class TitleRules(unittest.TestCase):
    def test_earlier_releases_fail(self):
        for title, arts in (("Gymnopédie No. 1", "Erik Satie"), ("Cello Suite BWV 1007", ""),
                            ("Nightcall (Piano Version)", "Fixture"), ("Song (2011 Remaster)", ""),
                            ("Blossom (Rerecorded)", ""), ("SONNE (in style of DOOM)", ""), ("E1M1", "")):
            self.assertTrue(titles.title_rules_fail(title, arts), title)

    def test_singers_and_lulling_words_fail(self):
        for title, arts in (("Track (feat. Someone)", ""), ("Lofi Coding Zone", ""), ("Night", "Chill Cafe")):
            self.assertTrue(titles.title_rules_fail(title, arts), (title, arts))

    def test_modern_instrumental_titles_pass(self):
        for title, arts in (("Lockdown", "Independent Artist"), ("Strobe", "deadmau5"), ("Persona", "Rival Consoles"),
                            ("", ""), (None, "")):
            self.assertFalse(titles.title_rules_fail(title, arts), title)

    def test_variant_suffix_is_removed_for_comparison(self):
        self.assertEqual(titles.VARIANT.sub("", "Glue (Official Video)").strip(), "Glue")
        self.assertEqual(titles.VARIANT.sub("", "Glue [2017 Remaster]").strip(), "Glue")
        self.assertEqual(titles.VARIANT.sub("", "Glue (Bicep)").strip(), "Glue (Bicep)")

    def test_farms_no_vocals_and_official_types(self):
        self.assertTrue(titles.FARM.search("Coding Music Lab"))
        self.assertFalse(titles.FARM.search("Charlotte de Witte"))
        self.assertTrue(titles.NO_VOCALS_TITLE.search("Track (Instrumental)"))
        self.assertTrue(titles.NO_VOCALS_TITLE.search("без слов"))
        self.assertIn("MUSIC_VIDEO_TYPE_ATV", titles.OFFICIAL)
        self.assertNotIn("MUSIC_VIDEO_TYPE_UGC", titles.OFFICIAL)

    def test_music_keeps_the_same_rule_objects(self):
        import music
        self.assertIs(music.title_rules_fail, titles.title_rules_fail)
        self.assertIs(music.FEAT, titles.FEAT)


class OneReissueRule(unittest.TestCase):
    """#199: the reissue words are one pattern, titles.REISSUE, read by the title check, modernity and the pool."""

    def test_modernity_and_music_read_the_titles_pattern(self):
        import music
        from rules import modernity
        self.assertIs(modernity.REISSUE, titles.REISSUE)
        self.assertIs(music.REISSUE, titles.REISSUE)
        self.assertFalse(hasattr(titles, "REWORK"), "REWORK is modernity's rework rule, not the reissue words")

    def test_pool_ready_leaves_out_tracks_by_the_shared_pattern(self):
        import music
        tmp = tempfile.TemporaryDirectory(prefix="test-", dir=CACHE)
        self.addCleanup(tmp.cleanup)
        with patch.object(music, "DB", str(Path(tmp.name) / "music.sqlite")):
            con = music.db()
        self.addCleanup(con.close)
        rows = [("reissue-fixture-1", "Lockdown Fixture", "Fixture Artist One"),
                ("reissue-fixture-2", "Glue Fixture (2017 Remaster)", "Fixture Artist Two"),
                ("reissue-fixture-3", "Zephyr Fixture", "Fixture Artist Three")]
        music.pool_add(con, [{"videoId": v, "title": t, "artists": a} for v, t, a in rows], "fixture")
        con.executemany("insert into tracks(videoId, title, artists, vtype) values(?, ?, ?, 'MUSIC_VIDEO_TYPE_ATV')", rows)
        con.commit()

        def ready():
            return sorted(t["videoId"] for t in music.pool_ready(con))

        with patch.dict(music._dis_cache, {"at": 0.0}):  # read the dislikes of this database, not another test's
            self.assertEqual(ready(), ["reissue-fixture-1", "reissue-fixture-3"])
            # pool_ready keeps no copy of its own: whatever the shared pattern says is what it leaves out
            with patch.object(music, "REISSUE", re.compile(r"\bzephyr\b", re.I)):
                self.assertEqual(ready(), ["reissue-fixture-1", "reissue-fixture-2"])


if __name__ == "__main__":
    unittest.main()
