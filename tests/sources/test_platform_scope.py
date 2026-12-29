"""M66 (supersedes M50): YouTube Music, Spotify and SoundCloud active by default; TikTok opt-in."""
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import catalog_sync
import feedback
import local_audio
import platform_scope
import sources
from sources.common import stats_table

DEFAULT_ENV = {'MUSIC_PLATFORMS': ''}
YOUTUBE_ONLY_ENV = {'MUSIC_PLATFORMS': 'youtube'}


class ScopeTests(unittest.TestCase):
    def test_default_includes_youtube_spotify_soundcloud_and_env_overrides(self):
        with patch.dict('os.environ', DEFAULT_ENV):
            self.assertEqual(platform_scope.active_platforms(), {'youtube', 'spotify', 'soundcloud'})
        with patch.dict('os.environ', {'MUSIC_PLATFORMS': 'YouTube, soundcloud, myspace'}):
            self.assertEqual(platform_scope.active_platforms(), {'youtube', 'soundcloud'})
        with patch.dict('os.environ', {'MUSIC_PLATFORMS': 'myspace'}):
            self.assertEqual(platform_scope.active_platforms(), {'youtube', 'spotify', 'soundcloud'})
        with patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube,spotify,soundcloud,tiktok'}):
            self.assertEqual(platform_scope.active_platforms(), {'youtube', 'spotify', 'soundcloud', 'tiktok'})

    def test_platform_of_ids_and_jobs(self):
        self.assertEqual([platform_scope.of_video(v) for v in ('sp:1', 'sc:2', 'tt:3', 'AbCdEf123_-')],
                         ['spotify', 'soundcloud', 'tiktok', 'youtube'])
        self.assertEqual(platform_scope.of_job(SimpleNamespace(NAME='spotify_search')), 'spotify')
        self.assertEqual(platform_scope.of_job(SimpleNamespace(NAME='x', platform='soundcloud')), 'soundcloud')
        self.assertEqual(platform_scope.of_job(sources.tiktok), 'tiktok')


class ShelvedPlatformsAreNotContactedTests(unittest.TestCase):
    def setUp(self):
        scope = patch.dict('os.environ', YOUTUBE_ONLY_ENV)
        scope.start(); self.addCleanup(scope.stop)

    def test_background_sources_respect_active_platform_scope(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        stats_table(con)
        jobs = [SimpleNamespace(NAME=n, platform=p, kind='k') for n, p in
                (('spotify_saved', 'spotify'), ('soundcloud_related', 'soundcloud'), ('tiktok_foryou', 'tiktok'),
                 ('youtube_home', 'youtube'))]
        with patch.object(sources, 'ALL', jobs), patch.object(sources.source_graph, 'kind_totals', return_value={}):
            self.assertEqual(sources.choose(con, now=1000).NAME, 'youtube_home')
            con.execute('create table feed_state(k text primary key,v text)')
            con.execute("insert into feed_state values('youtube_home:cooldown','5000')")
            self.assertIsNone(sources.choose(con, now=1000), 'shelved sources never stand in for YouTube')
        self.assertEqual({job.NAME for job in sources.ALL} >= {'spotify_search', 'tiktok_foryou'}, True,
                         'shelved modules stay importable for revival')

    def test_account_sync_respects_active_platform_scope(self):
        self.assertEqual([p for p, _ in catalog_sync.active_accounts()], ['youtube'])
        with patch.dict('os.environ', DEFAULT_ENV):
            self.assertEqual([p for p, _ in catalog_sync.active_accounts()], ['youtube', 'spotify', 'soundcloud'])

    def test_feedback_reaches_only_active_platforms(self):
        known = {'youtube': 'abcdefghijk', 'spotify': '456', 'soundcloud': '123', 'tiktok': '7'}
        with patch.object(feedback, '_targets', return_value=known):
            self.assertEqual(feedback.targets(None, 'sc:123'), {'youtube': 'abcdefghijk'})
        with patch.dict('os.environ', DEFAULT_ENV), patch.object(feedback, '_targets', return_value=known):
            self.assertEqual(feedback.targets(None, 'sc:123'),
                             {'youtube': 'abcdefghijk', 'spotify': '456', 'soundcloud': '123'})

    def test_downloads_never_fall_back_to_soundcloud_or_tiktok_when_shelved(self):
        sc_lookup = Mock(return_value=['https://soundcloud.com/a/b'])
        with patch.object(local_audio, 'download', side_effect=OSError('youtube failed')), \
                patch.object(local_audio, '_soundcloud_sources', sc_lookup):
            with self.assertRaises(OSError):
                local_audio._download_first(dict(videoId='AbCdEf123_-', title='T', artists='A'),
                                            ['https://music.youtube.com/watch?v=AbCdEf123_-'], None)
        sc_lookup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
