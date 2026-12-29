# -*- coding: utf-8 -*-
"""platforms/spotify.py and platforms/soundcloud.py: what the platform facts read from a track.

* A release suffix such as 'Original Mix' is a track, while a DJ mix, a mixtape, a live set or a set
  '@ venue' is not (issue #159).
* Which words in a SoundCloud uploader's description count as an earlier release (issue #158).
"""
import unittest

from platforms import soundcloud, spotify
from rules import modernity

FIVE_MIN_MS = 5 * 60 * 1000


def spotify_out(title, ms=FIVE_MIN_MS):
    return spotify.facts({"id": "x", "name": title, "duration_ms": ms})["hard_out"]


def soundcloud_out(title, ms=FIVE_MIN_MS):
    return soundcloud.facts({"id": 1, "title": title, "duration": ms})["hard_out"]


PLATFORMS = (("spotify", spotify_out), ("soundcloud", soundcloud_out))

RELEASES = ("Strobe - Original Mix", "Lockdown (Original Mix)", "Opus - Extended Mix", "Planet 9 (Radio Mix)",
            "Track (VIP Mix)", "Work (Club Mix)", "Glue (Dub Mix)", "Track (Someone Mix)", "Track (Someone Remix)",
            "Track (prod. @someone)", "Lockdown")

SETS = ("Summer DJ Mix 2025", "Warehouse DJ-Mix", "Night Drive Mixtape", "Megamix 2024", "Continuous Mix",
        "Ibiza Sessions (Mixed by Someone)", "Live Set at Fabric", "DJ Set - Warehouse", "One B2B Two",
        "Weekly Podcast 12", "Radio Show 300", "Episode 41", "Session Ep. 12", "Full Album", "Compilation",
        "Ambient Set @ Club", "Someone @ Berghain", "@ Fabric London")


class PlatformMixTitles(unittest.TestCase):
    def test_release_suffixes_are_tracks(self):
        for name, out in PLATFORMS:
            for title in RELEASES:
                with self.subTest(platform=name, title=title):
                    self.assertIsNone(out(title))

    def test_mixes_and_sets_are_out(self):
        for name, out in PLATFORMS:
            for title in SETS:
                with self.subTest(platform=name, title=title):
                    self.assertIn("a mix / set, not a track", out(title) or "")

    def test_a_long_upload_is_a_set_whatever_its_title(self):
        for name, out in PLATFORMS:
            with self.subTest(platform=name):
                self.assertIn("a mix / set, not a track", out("Strobe - Original Mix", 10 * 60 * 1000) or "")
                self.assertIn("too short", out("Strobe - Original Mix", 60 * 1000) or "")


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
