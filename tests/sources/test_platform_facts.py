# -*- coding: utf-8 -*-
"""platforms/soundcloud.py: which words in an uploader's description count as an earlier release (issue #158)."""
import unittest

from platforms import soundcloud
from rules import modernity


def track(description):
    # A new single: release date and upload are both 2025, so only the description can call it old.
    return {"id": 1, "title": "Aurora", "user": {"username": "Fixture Artist"}, "genre": "Electronic",
            "tag_list": "darksynth", "release_date": "2025-03-01T00:00:00Z", "created_at": "2025-03-02T10:00:00Z",
            "duration": 240000, "description": description}


def description_years(description):
    return [year for year, _, where in soundcloud.facts(track(description))["years"]
            if where.startswith("SoundCloud description")]


class SoundCloudDescription(unittest.TestCase):
    def test_classical_and_praise_words_are_not_an_old_year(self):
        for description in ("New neoclassical darksynth single. Out now on all platforms.",
                            "Classical strings over a modern beat.",
                            "An instant classic! Stream it everywhere.",
                            "A classic from our new 2025 EP.", ""):
            with self.subTest(description=description):
                self.assertEqual(description_years(description), [])
                self.assertGreaterEqual(modernity.from_facts(soundcloud.facts(track(description))).score,
                                        modernity.PASS)

    def test_a_dated_classic_is_still_an_earlier_release(self):
        for description, year in (("A classic from 1998, finally on SoundCloud.", 1998),
                                  ("classic 2009 electro", 2009)):
            with self.subTest(description=description):
                self.assertEqual(description_years(description), [year])
                result = modernity.from_facts(soundcloud.facts(track(description)))
                self.assertTrue(result.hard)
                self.assertLess(result.score, modernity.PASS)

    def test_other_notes_of_older_material_still_count(self):
        for description, year in (("℗ 2019 Fixture Records", 2019), ("(P) 2021", 2021),
                                  ("Originally released on vinyl.", 2000), ("2024 remaster", 2000),
                                  ("Re-upload of my old track", 2000), ("reupload", 2000)):
            with self.subTest(description=description):
                self.assertEqual(description_years(description), [year])
                self.assertLess(modernity.from_facts(soundcloud.facts(track(description))).score, modernity.PASS)


if __name__ == "__main__":
    unittest.main()
