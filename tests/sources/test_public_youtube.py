"""M09: seed candidates from public YouTube Music surfaces without any personal sign-in."""
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

import music
from sources import public_youtube as pub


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
        patch.object(pub, 'to_pool', side_effect=lambda con, tracks, name, detail: self.pooled.append((name, detail, [t['videoId'] for t in tracks])) or {'ok': len(tracks)}).start()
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


if __name__ == '__main__':
    unittest.main()
