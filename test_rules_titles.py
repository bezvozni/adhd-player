"""rules/titles.py: what each title rule keeps out and what it lets through."""
import unittest

from rules import titles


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


if __name__ == "__main__":
    unittest.main()
