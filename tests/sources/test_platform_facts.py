"""platforms/spotify.py and platforms/soundcloud.py: a release suffix such as 'Original Mix' is a track,
while a DJ mix, a mixtape, a live set or a set '@ venue' is not."""
import unittest

from platforms import soundcloud, spotify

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


if __name__ == "__main__":
    unittest.main()
