"""Lookups over more tracks than SQLite allows '?' parameters (~32k) must work: the Drive archive holds 54k+.
Before, they failed with "too many SQL variables" and the disk reserve stopped refilling."""
import sqlite3
import unittest

import highlights
import intro
import jev_mood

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
        # profiles() returns {} before any query when the table is missing, so the table must exist here.
        jev_mood.ensure(con)
        con.execute("insert into jev_mood(videoId,recipe,status,mood,confidence,updated) values('v39999',?,'ready','calm',.9,0)",
                    (jev_mood.RECIPE,))
        self.assertEqual(jev_mood.profiles(con, IDS), {"v39999": {"mood": ("calm", .9)}})


if __name__ == "__main__":
    unittest.main()
