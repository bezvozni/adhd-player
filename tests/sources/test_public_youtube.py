"""M09: seed candidates from public YouTube Music surfaces without any personal sign-in."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import music
import source_graph
import sources
from sources import public_youtube as pub
from sources.common import stats_table
from tests.paths import CACHE


class PublicYouTubeTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        self.y = MagicMock()
        self.y.get_charts.return_value = {'songs': {'items': [{'videoId': 'chart000001', 'title': 'Top'}]},
                                          'videos': {'items': [{'videoId': 'chart000002', 'title': 'Clip'}, {'title': 'no id'}]}}
        self.y.get_mood_categories.return_value = {'Moods & moments': [{'title': 'Focus', 'params': 'p-focus'}],
                                                   'Genres': [{'title': 'Electronic', 'params': 'p-el'}]}
        self.y.get_mood_playlists.return_value = [{'playlistId': 'PL1'}, {'playlistId': 'PL2'}]
        self.y.get_playlist.return_value = {'tracks': [{'videoId': 'mood0000001'}]}
        self.y.get_explore.return_value = {'new_releases': [{'browseId': 'MPRE1'}]}
        self.y.get_album.return_value = {'title': 'Fresh', 'year': '2026', 'tracks': [{'videoId': 'album000001'}]}
        self.pooled = []
        patch.object(pub, 'anonymous', return_value=self.y).start()
        patch.object(pub, 'to_pool', side_effect=lambda con, tracks, name, detail, source_id=None: self.pooled.append((name, detail, [t['videoId'] for t in tracks])) or {'ok': len(tracks)}).start()
        patch.object(music, 'retry', side_effect=lambda f, *a, **k: f(*a, **k)).start()
        patch.object(music, 'log').start()
        self.addCleanup(patch.stopall)

    def test_rotates_charts_moods_releases_and_pools_only_identified_tracks(self):
        results = [pub.step(self.con) for _ in range(3)]
        self.assertEqual([next(iter(r)) for r in results], ['charts', 'moods', 'releases'])
        self.assertEqual(self.pooled[0], ('youtube_public', 'charts ZZ', ['chart000001', 'chart000002']))
        self.assertEqual(self.pooled[1][2], ['mood0000001'])
        self.y.get_mood_playlists.assert_called_once_with('p-focus')
        self.assertEqual(self.pooled[2][2], ['album000001'])

    def test_playlists_and_albums_are_not_fetched_twice(self):
        for _ in range(6):
            pub.step(self.con)
        self.assertEqual([c.args[0] for c in self.y.get_playlist.call_args_list], ['PL1', 'PL2'])
        self.assertEqual(self.y.get_album.call_count, 1)

    def test_failure_is_reported_not_raised(self):
        self.y.get_charts.side_effect = ConnectionError('offline')
        self.assertIn('skipped', pub.step(self.con))

    def test_client_is_anonymous(self):
        patch.stopall()
        with patch('ytmusicapi.YTMusic') as client:
            pub._local.__dict__.clear()
            pub.anonymous()
        client.assert_called_once_with()   # no auth file, no cookies, no OAuth


class PublicYouTubeLearningTests(unittest.TestCase):
    """The real to_pool: what youtube_public pools must count for youtube_public when sources.choose learns."""

    def setUp(self):
        scope = patch.dict('os.environ', {'MUSIC_PLATFORMS': 'youtube'})
        scope.start()
        self.addCleanup(scope.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix='test-public-youtube-', dir=CACHE)
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(music, 'DB', str(Path(self.tmp.name) / 'fixture.sqlite'))
        p.start()
        self.addCleanup(p.stop)
        self.con = music.db()
        self.addCleanup(self.con.close)
        y = MagicMock()
        y.get_charts.return_value = {'songs': {'items': [{'videoId': 'chart000001', 'title': 'Top'}]},
                                     'videos': {'items': [{'videoId': 'chart000002', 'title': 'Clip'}]}}
        patch.object(pub, 'anonymous', return_value=y).start()
        patch.object(music, 'retry', side_effect=lambda f, *a, **k: f(*a, **k)).start()
        patch.object(music, 'verdict', return_value=('ok', '')).start()   # the rules need the network
        patch.object(music, 'log').start()
        self.addCleanup(patch.stopall)

    def test_pooled_tracks_belong_to_a_source_of_kind_public(self):
        self.assertIn('charts', pub.step(self.con))
        pooled = dict(self.con.execute('select videoId, source from pool'))
        self.assertEqual(pooled, {'chart000001': 'youtube_public: charts ZZ', 'chart000002': 'youtube_public: charts ZZ'})
        for vid in pooled:
            self.assertEqual([(s['platform'], s['kind'], s['key']) for s in source_graph.sources_for(self.con, vid)],
                             [(pub.platform, pub.kind, 'charts ZZ')])
        self.assertEqual((pub.platform, pub.kind), ('youtube', 'public'))
        # The catalog still keeps the page as it was offered, once per track.
        self.assertEqual(self.con.execute("""select count(*) from catalog_relation r join catalog_observation o
            on o.id=r.observation_id where o.source='discovery:page' and r.relation='offered'""").fetchone()[0], 2)

    def test_a_like_and_a_full_play_of_its_tracks_make_choose_prefer_it(self):
        pub.step(self.con)
        self.con.execute("insert into liked values('chart000001', 'Top', 'A', '2026-12-29')")
        self.con.execute("insert into plays(videoId, outcome, length_s, heard_s) values('chart000002', 'done', 200, 200)")
        # radio ran last, so choose leaves it out. home has the same steps and no feedback, and wins a tie:
        # youtube_public is chosen only when the like and the full play of its tracks count for it.
        home = SimpleNamespace(NAME='youtube_home', platform='youtube', kind='home')
        radio = SimpleNamespace(NAME='youtube_radio', platform='youtube', kind='radio')
        now = 10_000_000
        stats_table(self.con)
        self.con.executemany("insert into source_stats(source, steps, last_step) values(?, 10, datetime(?, 'unixepoch'))",
                             [(home.NAME, now - 60), (pub.NAME, now - 120), (radio.NAME, now - 10)])
        self.con.commit()
        with patch.object(sources, 'ALL', [home, pub, radio]):
            self.assertIs(sources.choose(self.con, now=now), pub)


if __name__ == '__main__':
    unittest.main()
