"""The genre + year search seeds follow the calendar (#247): this year and the year before, with no code change."""
import datetime
import re
import sqlite3
import types
import unittest
from unittest.mock import Mock, patch

import catalog
from sources import common, feeds, platform_search, search_tracks, user_playlists

YEAR = re.compile(r"\b20\d\d\b")
NEW_YEARS_EVE = datetime.date(2026, 12, 31)
NEW_YEAR = datetime.date(2027, 1, 1)

# The lists as they were written by hand in 2026: until January 1 the templates must give exactly these.
START_2026 = [
    "techno 2026", "techno 2025", "hard techno 2026", "melodic techno 2026", "dark techno", "industrial techno 2025",
    "drum and bass 2026", "drum and bass instrumental", "neurofunk 2025", "liquid drum and bass 2026",
    "synthwave 2026", "darksynth 2025", "cyberpunk instrumental", "retrowave 2025", "midtempo bass 2025",
    "phonk instrumental 2025", "drift phonk 2026", "dubstep 2026", "electro house 2026", "progressive house 2025",
    "breakbeat 2025", "trance 2026", "afro house instrumental", "game soundtrack 2025", "doom metal soundtrack",
    "electronic instrumental 2026", "cinematic electronic 2025", "hybrid trailer music 2025",
]
PLAYLIST_YEAR_SEEDS_2026 = [
    "techno 2025", "techno 2026", "drum and bass 2025", "drum and bass 2026", "synthwave 2025", "synthwave 2026",
    "cyberpunk 2025", "cyberpunk 2026", "dark techno 2026", "melodic techno 2026", "progressive house 2026",
    "hard techno 2026", "electronic instrumental 2026", "instrumental 2025", "instrumental 2026", "gaming music 2026",
]


def years(queries):
    return {int(y) for q in queries for y in YEAR.findall(q)}


def on(day):
    return patch.object(common, "today", return_value=day)


class SeedTemplateTests(unittest.TestCase):
    TEMPLATES = {"search_tracks.START_TEMPLATES": search_tracks.START_TEMPLATES,
                 "user_playlists.QUERY_TEMPLATES": user_playlists.QUERY_TEMPLATES}

    def test_no_seed_template_writes_a_year(self):
        for name, templates in self.TEMPLATES.items():
            with self.subTest(name):
                self.assertEqual([t for t in templates if YEAR.search(t)], [])
                filled = common.seed_queries(templates, NEW_YEAR)
                self.assertEqual([q for q in filled if "{" in q or "}" in q], [])
                self.assertEqual(len(set(filled)), len(filled), "a template repeats another")

    def test_until_new_year_the_queries_are_the_ones_written_in_2026(self):
        self.assertEqual(search_tracks.start_queries(NEW_YEARS_EVE), START_2026)
        playlist_seeds = user_playlists.queries(NEW_YEARS_EVE)
        self.assertEqual([q for q in playlist_seeds if YEAR.search(q)], PLAYLIST_YEAR_SEEDS_2026)
        self.assertEqual(len(playlist_seeds), 67)

    def test_from_january_1_they_ask_for_the_new_year_and_the_year_before(self):
        for day in (NEW_YEAR, datetime.date(2027, 12, 31), datetime.date(2031, 6, 15)):
            with self.subTest(day=day):
                start, playlist_seeds = search_tracks.start_queries(day), user_playlists.queries(day)
                self.assertEqual(years(start), {day.year, day.year - 1})
                self.assertEqual(years(playlist_seeds), {day.year, day.year - 1})
                self.assertIn(f"techno {day.year}", start)
                self.assertIn(f"techno {day.year - 1}", start)
                self.assertIn(f"gaming music {day.year}", playlist_seeds)
                self.assertEqual(len(start), len(START_2026))

    def test_a_running_worker_switches_at_midnight_without_a_restart(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript("create table liked(artists text, at text); create table plays(id integer primary key, "
                          "artists text, outcome text)")
        with on(NEW_YEARS_EVE):
            self.assertIn("techno 2025", search_tracks.start_queries())
            self.assertIn("instrumental 2025", user_playlists.queries())
        with on(NEW_YEAR):
            self.assertNotIn("techno 2025", search_tracks.start_queries())
            self.assertIn("techno 2027", search_tracks.start_queries())
            self.assertIn("instrumental 2027", user_playlists.queries())
            spotify_playlist_queries = feeds._sp_playlist_queries(con)
        # the Spotify playlist feed searches by genre alone, as before
        self.assertEqual([q for q in spotify_playlist_queries if YEAR.search(q)], [])
        self.assertIn("techno", spotify_playlist_queries)

    def test_the_year_is_read_from_the_clock_at_every_call(self):
        clock = [NEW_YEARS_EVE]

        class FakeDate(datetime.date):
            @classmethod
            def today(cls):
                return clock[0]

        with patch.object(common, "datetime", types.SimpleNamespace(date=FakeDate)):
            self.assertEqual(common.today(), NEW_YEARS_EVE)
            self.assertIn("techno 2025", search_tracks.start_queries())
            clock[0] = NEW_YEAR
            self.assertEqual(common.today(), NEW_YEAR)
            self.assertNotIn("techno 2025", search_tracks.start_queries())
            self.assertIn("techno 2027", search_tracks.start_queries())

    def test_stale_seeds_are_only_what_a_template_made_in_an_earlier_year(self):
        queries = ["techno 2025", "techno 2026", "techno 2027", "hard techno 2025", "dubstep 2026", "dark techno",
                   "techno", "Techno 2025", "techno 2025 mix", "best techno 2025", "neurofunk 2026"]
        self.assertEqual(common.stale_seeds(queries, search_tracks.START_TEMPLATES, NEW_YEAR),
                         ["techno 2025", "hard techno 2025", "dubstep 2026"])
        self.assertEqual(common.stale_seeds(START_2026, search_tracks.START_TEMPLATES, NEW_YEARS_EVE), [])


class SeedTableTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)

    def rows(self, sql, *args):
        return [r[0] for r in self.con.execute(sql, args)]

    def test_search_tracks_retires_last_years_start_queries_and_runs_the_new_ones_first(self):
        self.con.execute("create table liked(videoId text, artists text)")
        with on(NEW_YEARS_EVE):
            search_tracks._tables(self.con)
        self.con.execute("update st_q set runs=3, found=40, passed=20")
        self.con.execute("insert into st_q(query, origin, runs) values('Techno 2024 Mix', 'user playlist name', 1)")
        self.con.execute("insert into st_q(query, origin, runs) values('hard techno 2024', 'user playlist name', 1)")
        self.con.commit()
        asked = []
        songs = Mock(side_effect=lambda q, n: asked.append(q) or [])
        with on(NEW_YEAR), patch.object(search_tracks.ytsearch, "songs", songs), \
                patch.object(search_tracks, "to_pool", return_value={"candidates": 0, "passed": 0}):
            search_tracks.step(self.con)
            search_tracks.step(self.con)
        start = self.rows("select query from st_q where origin='start'")
        self.assertEqual(sorted(start), sorted(search_tracks.start_queries(NEW_YEAR)))
        self.assertEqual(years(start), {2026, 2027})
        # the listeners' own playlist names keep their years: only our seeds retire
        self.assertEqual(self.rows("select query from st_q where origin='user playlist name' order by query"),
                         ["Techno 2024 Mix", "hard techno 2024"])
        new = set(search_tracks.start_queries(NEW_YEAR)) - set(START_2026)
        self.assertEqual(len(asked), 2 * search_tracks.QUERIES_PER_STEP)
        self.assertLessEqual(set(asked), new)

    def test_platform_search_leaves_out_the_stale_start_rows_that_st_q_keeps(self):
        catalog.ensure(self.con)
        # search_tracks ran in 2026 and gets no turns since, so st_q still holds its 2026 start rows
        self.con.execute("create table st_q(query text primary key, origin text, runs integer default 0, "
                         "found integer default 0, passed integer default 0, last_run text)")
        self.con.executemany("insert into st_q(query, origin, runs, found, passed) values(?, 'start', 4, 40, 9)",
                             [(q,) for q in START_2026])
        # the listeners' playlist names and artists, even ones that read like an old seed, are not our seeds
        theirs = ["Night Drive 2024", "synthwave 2024", "trance 2025"]
        self.con.executemany("insert into st_q(query, origin, passed) values(?, 'user playlist name', 3)",
                             [(q,) for q in theirs[:2]])
        self.con.execute("insert into st_q(query, origin) values('trance 2025', 'listened/liked artist')")
        self.con.commit()
        with on(NEW_YEARS_EVE):
            platform_search._tables(self.con, "soundcloud")
            platform_search._tables(self.con, "spotify")
        self.con.execute("update fq set runs=2, found=50, passed=10")
        self.con.commit()
        asked = []
        call = Mock(side_effect=lambda path, **kw: asked.append(kw["q"]) or {"collection": []})
        with on(NEW_YEAR), patch("sc.call", call), \
                patch.object(platform_search.foreign, "to_pool", return_value={"candidates": 0, "passed": 0}):
            for _ in range(len(START_2026) + 5):
                platform_search.soundcloud_step(self.con)
        stale = common.stale_seeds(START_2026, search_tracks.START_TEMPLATES, NEW_YEAR)
        self.assertTrue(stale)
        self.assertEqual(set(asked) & set(stale), set())
        new = set(search_tracks.start_queries(NEW_YEAR)) - set(START_2026)
        self.assertEqual(set(asked[:len(new)]), new, "the new year's queries run first")
        self.assertEqual(set(self.rows("select query from fq")) & set(stale), set(), "retired for every platform")
        for platform in ("soundcloud", "spotify"):
            self.assertLessEqual(set(theirs), set(self.rows("select query from fq where platform=?", platform)))
        self.assertEqual(self.rows("select runs from fq where platform='spotify' and query='synthwave 2024'"), [2])

    def test_user_playlists_retire_last_years_seeds_and_keep_generated_queries(self):
        self.con.execute("create table pool(videoId text primary key, title text, artists text, added_at text, "
                         "source text)")
        with on(NEW_YEARS_EVE):
            user_playlists.disc_tables(self.con)
        self.con.execute("insert into q(query, origin) values('synthwave 2024', 'generated')")
        self.con.commit()
        with on(NEW_YEAR):
            user_playlists.disc_tables(self.con)
        seeds = self.rows("select query from q where origin='seed'")
        self.assertEqual(sorted(seeds), sorted(user_playlists.queries(NEW_YEAR)))
        self.assertEqual(years(seeds), {2026, 2027})
        self.assertIn("synthwave 2024", self.rows("select query from q where origin='generated'"))

    def test_grow_queries_never_turns_a_year_into_a_query(self):
        self.con.execute("create table pool(videoId text primary key, title text, artists text, added_at text, "
                         "source text)")
        with on(NEW_YEAR):
            user_playlists.disc_tables(self.con)
        self.con.executemany("insert into pl(id, title, yield) values(?, ?, 0.5)",
                             [("a", "Darkwave 2027 drive"), ("b", "2027 darkwave night"), ("c", "Night 2027")])
        self.con.commit()
        user_playlists.grow_queries(self.con)
        generated = self.rows("select query from q where origin='generated'")
        self.assertIn("darkwave music", generated)
        self.assertNotIn("2027 music", generated)


if __name__ == "__main__":
    unittest.main()
