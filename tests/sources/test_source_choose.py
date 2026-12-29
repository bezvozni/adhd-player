"""Source availability must precede exploration and learned preference."""
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import source_graph
import sources
from sources.common import stats_table

# setUp replaces kind_totals with fixed totals; the tests that feed real plays through the
# source graph put the real one back.
KIND_TOTALS = source_graph.kind_totals


class SourceChooseTests(unittest.TestCase):
    def setUp(self):
        # M50 shelves non-YouTube platforms by default; these tests keep the multi-platform contract for revival.
        scope = patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube,spotify,soundcloud,tiktok'})
        scope.start(); self.addCleanup(scope.stop)
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        stats_table(self.con)
        self.liked = SimpleNamespace(NAME='favoured', platform='spotify', kind='saved')
        self.other = SimpleNamespace(NAME='available', platform='youtube', kind='home')
        p = patch.object(sources, 'ALL', [self.liked, self.other])
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(sources.source_graph, 'kind_totals', return_value={
            ('spotify', 'saved'): dict(liked=20, played=20, done=20, skipped=0, skip_events=0)})
        self.feedback = p.start()
        self.addCleanup(p.stop)

    def cooldown(self, job, until):
        self.con.execute('create table if not exists feed_state(k text primary key,v text)')
        self.con.execute('insert or replace into feed_state values(?,?)', (job.NAME + ':cooldown', str(until)))

    def tried(self):
        self.con.executemany('insert into source_stats(source,steps) values(?,10)',
                             [(self.liked.NAME,), (self.other.NAME,)])

    def at(self, job, timestamp):
        self.con.execute("update source_stats set last_step=datetime(?,'unixepoch') where source=?",
                         (timestamp, job.NAME))

    def event(self, timestamp, outcome='alt_x'):
        self.con.execute('create table if not exists plays(id integer primary key,outcome text,at text)')
        self.con.execute("insert into plays(outcome,at) values(?,datetime(?,'unixepoch'))", (outcome, timestamp))

    def test_cooled_favourite_cannot_starve_an_available_feed(self):
        self.tried()
        self.assertIs(sources.choose(self.con, now=100), self.liked)
        self.cooldown(self.liked, 1000)
        self.assertIs(sources.choose(self.con, now=100), self.other)

    def test_untried_feed_does_not_bypass_cooldown_and_returns_at_exact_expiry(self):
        self.cooldown(self.liked, 1000)
        self.assertIs(sources.choose(self.con, now=999.99), self.other)
        self.assertIs(sources.choose(self.con, now=1000), self.liked)

    def test_all_cooling_returns_none_without_fetching_feedback(self):
        self.cooldown(self.liked, 1000)
        self.cooldown(self.other, 2000)
        self.assertIsNone(sources.choose(self.con, now=100))
        self.feedback.assert_not_called()
        self.assertIs(sources.choose(self.con, now=1000), self.liked)

    def test_fresh_database_has_no_feed_state_and_keeps_untried_order(self):
        self.assertFalse(self.con.execute("select 1 from sqlite_master where name='feed_state'").fetchone())
        self.assertIs(sources.choose(self.con, now=100), self.liked)

    def test_default_clock_and_cooldown_value_are_not_fixed_at_import(self):
        self.cooldown(self.liked, 1000)
        with patch.object(sources.time, 'time', return_value=999):
            self.assertIs(sources.choose(self.con), self.other)
        with patch.object(sources.time, 'time', return_value=1000):
            self.assertIs(sources.choose(self.con), self.liked)

    def test_recent_skips_rotate_oldest_available_channel_even_against_likes(self):
        self.tried()
        third = SimpleNamespace(NAME='third', platform='soundcloud', kind='related')
        self.con.execute("insert into source_stats(source,steps,last_step) values('third',3,datetime(700,'unixepoch'))")
        self.at(self.liked, 800)
        self.at(self.other, 900)
        self.event(990)
        with patch.object(sources, 'ALL', [self.liked, self.other, third]):
            expected = [third, self.liked, self.other]
            for i, job in enumerate(expected):
                self.assertIs(sources.choose(self.con, now=1000+i), job)
                self.at(job, 1000+i)

    def test_recent_early_skip_respects_cooldown_and_excludes_future_events(self):
        self.tried()
        self.at(self.liked, 800)
        self.at(self.other, 900)
        self.event(995, 'early')
        self.cooldown(self.liked, 1100)
        self.assertIs(sources.choose(self.con, now=1000), self.other)
        self.con.execute('delete from plays')
        self.event(1001)
        self.cooldown(self.liked, 0)
        self.assertIs(sources.choose(self.con, now=1000), self.liked)

    def test_skip_cutoff_uses_supplied_clock_at_45_second_boundary(self):
        self.tried()
        self.at(self.liked, 900)
        self.at(self.other, 800)
        third = SimpleNamespace(NAME='third', platform='soundcloud', kind='related')
        self.con.execute("insert into source_stats(source,steps,last_step) values('third',10,datetime(950,'unixepoch'))")
        self.event(955)
        with patch.object(sources, 'ALL', [self.liked, self.other, third]):
            self.assertIs(sources.choose(self.con, now=1000), self.other)
            self.assertIs(sources.choose(self.con, now=1001), self.liked)

    def test_overdue_feed_is_revisited_at_exact_deadline_despite_other_sources_quality(self):
        self.tried()
        third = SimpleNamespace(NAME='third', platform='tiktok', kind='feed')
        self.con.execute("insert into source_stats(source,steps,last_step) values('third',10,datetime(4999,'unixepoch'))")
        self.at(self.liked, 4900)
        self.at(self.other, 4101)
        with patch.object(sources, 'ALL', [self.liked, self.other, third]):
            self.assertIs(sources.choose(self.con, now=5000), self.liked)
            self.at(self.other, 4100)
            self.assertIs(sources.choose(self.con, now=5000), self.other)
            self.cooldown(self.other, 6000)
            self.assertIs(sources.choose(self.con, now=5000), self.liked)

    def test_normal_choice_never_repeats_last_job_when_an_alternative_is_available(self):
        self.tried()
        self.at(self.other, 800)
        self.at(self.liked, 900)
        self.assertIs(sources.choose(self.con, now=1000), self.other)
        self.at(self.other, 1000)
        self.assertIs(sources.choose(self.con, now=1001), self.liked)
        self.cooldown(self.other, 1100)
        self.assertIs(sources.choose(self.con, now=1002), self.liked)

    def test_feedback_is_read_only_for_the_learned_choice(self):
        # Untried, rapid-skip and overdue turns return before scoring, so they read no feedback (#188).
        with patch.object(sources.source_graph, 'report') as full_report:
            self.assertIs(sources.choose(self.con, now=1000), self.liked)
            self.tried()
            self.at(self.liked, 800)
            self.at(self.other, 900)
            self.event(990)
            self.assertIs(sources.choose(self.con, now=1000), self.liked)
            self.con.execute('delete from plays')
            self.assertIs(sources.choose(self.con, now=5000), self.liked)
            self.feedback.assert_not_called()
            full_report.assert_not_called()
            self.at(self.liked, 950)
            self.assertIs(sources.choose(self.con, now=1000), self.other)
            self.feedback.assert_called_once_with(self.con)
            full_report.assert_not_called()

    def test_learned_choice_sums_the_feedback_of_every_source_of_a_platform_and_kind(self):
        self.feedback.side_effect = KIND_TOTALS
        self.con.executescript("""
          create table tracks(videoId text primary key,title text,artists text);
          create table liked(videoId text primary key,title text,artists text,at text);
          create table disliked(videoId text,title text,artists text,at text,primary key(videoId,title));
          create table plays(id integer primary key,videoId text,length_s real,heard_s real,outcome text,at text);
        """)
        for platform, kind, key, vid in (('spotify', 'saved', 'a', 'sp:a'), ('spotify', 'saved', 'b', 'sp:b'),
                                         ('youtube', 'home', 'h', 'yt-h')):
            self.con.execute('insert or ignore into tracks(videoId) values(?)', (vid,))
            source_graph.link(self.con, vid, source_graph.register(self.con, platform, kind, key))
        # Home: 2 of 3 plays finished (0.4). Each saved playlist alone: 1 of 1 (1/3); both together: 2 of 2 (0.5).
        self.con.executemany("insert into plays(videoId,outcome) values(?,?)",
                             [('yt-h', 'done'), ('yt-h', 'done'), ('yt-h', 'stopped'), ('sp:a', 'done'), ('sp:b', 'done')])
        self.tried()
        with patch.object(sources, 'ALL', [self.other, self.liked]):
            self.assertIs(sources.choose(self.con, now=1000), self.liked)
        self.feedback.assert_called_once_with(self.con)

    def test_skips_demote_a_feed_but_an_unexplored_feed_is_kept(self):
        # Plays reach the choice through the source graph, matched to a feed by its platform and kind.
        bad = SimpleNamespace(NAME='bad', platform='soundcloud', kind='search')
        new = SimpleNamespace(NAME='new', platform='spotify', kind='search')
        good = SimpleNamespace(NAME='good', platform='tiktok', kind='feed')
        self.con.executescript("""
          create table tracks(videoId text primary key,title text,artists text);
          create table pool(videoId text primary key,title text,artists text,source text);
          create table liked(videoId text primary key,title text,artists text,at text);
          create table disliked(videoId text,title text,artists text,at text,primary key(videoId,title));
          create table plays(id integer primary key,videoId text,length_s real,heard_s real,outcome text,at text);
        """)
        for job in (bad, new, good):
            vid = job.NAME + '-track'
            self.con.execute("insert into tracks values(?,?,'Fixture')", (vid, vid))
            source_graph.link(self.con, vid, source_graph.register(self.con, job.platform, job.kind, job.NAME))
        # Equal turns, all taken in the last 15 minutes: only what was heard tells the feeds apart.
        self.con.executemany("insert into source_stats(source,steps,last_step) values(?,10,datetime(?,'unixepoch'))",
                             [('bad', 4700), ('new', 4800), ('good', 4900)])
        with patch.object(sources, 'ALL', [bad, new, good]), \
             patch.object(sources.source_graph, 'kind_totals', KIND_TOTALS):
            # Nothing heard yet: the feeds tie and the first one other than the last job is taken.
            self.assertIs(sources.choose(self.con, now=5000), bad)
            # Eight fast skips an hour ago on one feed, one track heard to the end and liked on another.
            self.con.executemany("insert into plays(videoId,length_s,heard_s,outcome,at) "
                                 "values('bad-track',100,2,'alt_x',datetime(1400,'unixepoch'))", [()] * 8)
            self.con.execute("insert into plays(videoId,length_s,heard_s,outcome,at) "
                             "values('good-track',100,100,'done',datetime(1400,'unixepoch'))")
            self.con.execute("insert into liked values('good-track','Good','A','now')")
            # The last job was the liked feed; the feed nobody has heard yet wins over the skipped one.
            self.assertIs(sources.choose(self.con, now=5000), new)
            # Once the unexplored feed has had its turn, the liked one still beats the skipped one.
            self.at(new, 4950)
            self.assertIs(sources.choose(self.con, now=5000), good)


    def test_frequent_skips_try_native_tiktok_early_without_repeating_or_ignoring_cooldown(self):
        self.tried()
        self.con.execute("insert into source_stats(source,steps,last_step) values(?,10,datetime(800,'unixepoch'))",(sources.tiktok.NAME,))
        self.at(self.liked,900);self.at(self.other,950)
        self.con.execute('create table plays(id integer primary key,outcome text,at text,dwell_s real,heard_s real)')
        for at in (980,985,990):
            self.con.execute("insert into plays(outcome,at,dwell_s) values('early',datetime(?,'unixepoch'),3)",(at,))
        with patch.object(sources,'ALL',[self.liked,self.other,sources.tiktok]):
            self.assertIs(sources.choose(self.con,now=1000),sources.tiktok)
            self.at(sources.tiktok,1000)
            self.assertIsNot(sources.choose(self.con,now=1001),sources.tiktok)
            self.at(sources.tiktok,800)
            self.cooldown(sources.tiktok,2000)
            self.assertIsNot(sources.choose(self.con,now=1000),sources.tiktok)


if __name__ == '__main__':
    unittest.main()
