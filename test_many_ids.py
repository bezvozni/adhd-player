"""Lookups over more tracks than SQLite allows '?' parameters (~32k) must work: the Drive archive holds 54k+.
Before, they failed with "too many SQL variables" and the disk reserve stopped refilling."""
import os
import sqlite3
import unittest

os.makedirs(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache"), exist_ok=True)
import highlights  # noqa: E402
import intro  # noqa: E402
import jev_mood  # noqa: E402

IDS = [f"v{i}" for i in range(40000)]


class ManyIds(unittest.TestCase):
    def test_highlights_for_40k_tracks(self):
        con = sqlite3.connect(":memory:")
        con.execute("create table section_index(videoId text, audio_key text)")
        con.execute("create table track_section(audio_key text, ms integer, kind text, strength real)")
        con.execute("insert into section_index values('v39999','k')")
        con.execute("insert into track_section values('k',1500,'drop',0.9)")
        result = highlights.for_tracks(con, IDS)
        self.assertEqual(result["v39999"][0]["offset"], 1.5)

    def test_openings_and_mood_profiles_for_40k_tracks(self):
        con = sqlite3.connect(":memory:")
        con.execute("create table intro_track(videoId text, audio_key text)")
        con.execute("create table intro_signature(audio_key text, version integer, features blob)")
        self.assertEqual(intro.openings(con, IDS), {})
        if jev_mood._exists(con) is False:
            con.execute("create table jev_mood(videoId text, recipe text, status text, mood text, confidence real, "
                        "energy real, energy_confidence real)")
        try:
            jev_mood.profiles(con, IDS)
        except sqlite3.OperationalError as error:
            self.assertNotIn("too many SQL variables", str(error))


if __name__ == "__main__":
    unittest.main()
