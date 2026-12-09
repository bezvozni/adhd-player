"""Provider envelopes, bounded requests, persistent rotation, provenance."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import source_graph
from sources import feeds


class FeedTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).parent / 'cache'
        cache.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix='test-feeds-', dir=cache)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'fixture.sqlite'
        self.con = sqlite3.connect(self.path)
        self.addCleanup(lambda: self.con.close())
        self.con.executescript("""
          create table tracks(videoId text primary key,title text,artists text,yt_twin text);
          create table pool(videoId text primary key,title text,artists text,source text);
          create table liked(videoId text primary key,title text,artists text,at text);
          create table disliked(videoId text,title text);
          create table plays(id integer primary key,videoId text,length_s real,heard_s real,outcome text);
        """)
        self.deliveries = []
        for module in (feeds.foreign, feeds.common):
            p = patch.object(module, 'to_pool', side_effect=self.deliver)
            p.start()
            self.addCleanup(p.stop)

    def deliver(self, con, rows, name, detail, source_id):
        self.deliveries.append((name, rows, source_id))
        for t in rows:
            vid = t.get('videoId') or t['id']
            con.execute('insert or ignore into tracks(videoId,title) values(?,?)', (vid, t.get('title')))
            source_graph.link(con, vid, source_id)
        con.commit()
        return {'candidates': len(rows), 'passed': len(rows)}

    def job(self, name):
        return next(j for j in feeds.JOBS if j.NAME == name)

    def like(self, vid, twin=None):
        self.con.execute('insert into tracks(videoId,title,yt_twin) values(?,?,?)', (vid, 'Seed', twin))
        self.con.execute("insert into liked values(?,'Seed','A','2026-11-24')", (vid,))
        self.con.commit()

    def test_native_spotify_recommendations_are_not_labelled_as_search(self):
        def get(path, **params):
            if path == 'me/top/tracks':
                return {'items': [{'id': 'seed'}]}
            self.assertEqual(path, 'recommendations')
            self.assertEqual(params, {'seed_tracks': 'seed', 'limit': 8})
            return {'tracks': [{'id': 'recommended', 'name': 'Native recommendation'}]}
        with patch.object(feeds.spotify, 'get', side_effect=get):
            result = self.job('spotify_recommendations').step(self.con)
        self.assertEqual(result['feed']['kind'], 'recommendations')
        self.assertEqual(source_graph.sources_for(self.con, 'sp:recommended')[0]['kind'], 'recommendations')

    def test_restricted_spotify_recommendations_back_off_without_search_fallback(self):
        error = HTTPError('https://example.test/private', 404, 'Not available', {}, None)
        with patch.object(feeds.spotify, 'get', side_effect=error) as get:
            first = self.job('spotify_recommendations').step(self.con)
            second = self.job('spotify_recommendations').step(self.con)
        self.assertEqual(get.call_count, 1)
        self.assertIn('404', first['skipped'])
        self.assertIn('404', second['skipped'])
        self.assertEqual(self.deliveries, [])

    def test_saved_tracks_page_cursor_survives_new_connection_and_bounds_candidates(self):
        job = self.job('spotify_saved')
        rows = [{'track': {'id': str(i), 'name': 'Song'}} for i in range(12)]
        with patch.object(feeds.spotify, 'get', return_value={'items': rows, 'next': 'page2'}) as get:
            self.assertIn('feed', job.step(self.con))
            self.con.close()
            self.con = sqlite3.connect(self.path)
            self.assertIn('feed', job.step(self.con))
        self.assertEqual(get.call_args_list[0].kwargs['offset'], 0)
        self.assertEqual(get.call_args_list[1].kwargs['offset'], 8)
        self.assertEqual(len(self.deliveries[0][1]), 8)
        self.assertEqual(self.deliveries[0][2], self.deliveries[1][2])
        self.assertEqual(source_graph.sources_for(self.con, 'sp:0')[0]['kind'], 'saved')

    def test_spotify_new_playlist_item_envelope_and_concrete_playlist_provenance(self):
        def get(path, **kw):
            if path == 'me/playlists':
                return {'items': [{'id': 'playlist-A', 'name': 'A'}]}
            self.assertEqual(path, 'playlists/playlist-A/items')
            return {'items': [{'item': {'id': 'song-A', 'name': 'Song'}},
                              {'track': {'id': 'song-B', 'name': 'Old envelope'}},
                              {'item': {'id': 'episode', 'type': 'episode'}},
                              {'item': None}, {'is_local': True, 'item': {'id': 'local'}}]}
        with patch.object(feeds.spotify, 'get', side_effect=get):
            result = self.job('spotify_playlists').step(self.con)
        self.assertEqual(result['feed']['candidates'], 2)
        src = source_graph.sources_for(self.con, 'sp:song-A')[0]
        self.assertEqual((src['platform'], src['kind'], src['key']), ('spotify', 'playlist', 'playlist-A'))

    def test_artist_catalog_uses_albums_not_unavailable_top_tracks(self):
        def get(path, **kw):
            if path == 'me/top/artists':
                return {'items': [{'id': 'artist-A', 'name': 'Artist'}]}
            if path == 'me/following':
                return {'artists': {'items': [{'id': 'artist-B', 'name': 'Following'}]}}
            if path.endswith('/albums'):
                return {'items': [{'id': 'album', 'release_date': '2026', 'album_type': 'album'}]}
            self.assertEqual(path, 'albums/album/tracks')
            return {'items': [{'id': 'track-' + str(len(self.deliveries)), 'name': 'Song'}]}
        with patch.object(feeds.spotify, 'get', side_effect=get) as mock:
            a = self.job('spotify_artist_catalog').step(self.con)
            b = self.job('spotify_artist_catalog').step(self.con)
        self.assertEqual((a['feed']['key'], b['feed']['key']), ('artist-A', 'artist-B'))
        self.assertFalse(any('top-tracks' in c.args[0] for c in mock.call_args_list))
        self.assertTrue(self.deliveries[0][1][0]['years'])

    def test_sc_related_rotates_known_seeds_and_excludes_seed_from_results(self):
        self.like('sc:1')
        self.like('sc:2')
        with patch.object(feeds.sc, 'related', side_effect=lambda seed, n: [
                {'id': int(seed), 'title': 'Seed'}, {'id': 9, 'title': 'Related'}]) as mock:
            a = self.job('soundcloud_related').step(self.con)
            b = self.job('soundcloud_related').step(self.con)
        self.assertEqual([c.args[0] for c in mock.call_args_list], ['1', '2'])
        self.assertEqual(a['feed']['candidates'], 1)
        self.assertEqual({r['key'] for r in source_graph.sources_for(self.con, 'sc:9')}, {'sc:1', 'sc:2'})
        self.assertNotEqual(a['feed']['source_id'], b['feed']['source_id'])

    def test_sc_playlist_search_and_stub_resolution_remain_bounded(self):
        def call(path, **kw):
            if path == 'users/7/playlists':
                return {'collection': []}
            if path == 'search/playlists':
                return {'collection': [{'id': 77}]}
            if path == 'playlists/77':
                return {'id': 77, 'title': 'Playlist', 'tracks': [{'id': i} for i in range(1, 30)]}
            self.assertEqual(path, 'tracks')
            self.assertLessEqual(len(kw['ids'].split(',')), 8)
            return [{'id': int(i), 'title': 'Resolved'} for i in kw['ids'].split(',')]
        with patch.object(feeds.sc, 'me', return_value={'id': 7}), patch.object(feeds.sc, 'call', side_effect=call):
            a = self.job('soundcloud_playlists').step(self.con)
            b = self.job('soundcloud_playlists').step(self.con)
        self.assertEqual((a['feed']['candidates'], b['feed']['candidates']), (8, 8))
        self.assertEqual(self.deliveries[0][1][0]['id'], 'sc:1')
        self.assertEqual(self.deliveries[1][1][0]['id'], 'sc:9')
        self.assertEqual(a['feed']['key'], '77')

    def test_yt_home_rotates_shelves_and_provider_playlists(self):
        y = Mock()
        y.get_home.return_value = [
            {'title': 'For you', 'contents': [{'videoId': 'v' + str(i)} for i in range(12)]},
            {'title': 'Mixes', 'contents': [{'playlistId': 'RDmix', 'title': 'Mix'}]}]
        y.get_watch_playlist.return_value = {'tracks': [{'videoId': 'mix-song'}]}
        with patch.object(feeds.music, 'api', return_value=y):
            result = [self.job('youtube_home').step(self.con) for _ in range(3)]
        self.assertEqual([x['feed']['candidates'] for x in result], [8, 1, 4])
        y.get_watch_playlist.assert_called_once_with(playlistId='RDmix', limit=100)
        self.assertEqual(result[1]['feed']['key'], 'RDmix')

    def test_home_reads_beyond_first_page_and_does_not_starve_playlist_tracks(self):
        y = Mock()
        y.get_home.return_value = [{'title': 'Mixed', 'contents': [{'videoId': 'single'}, {'playlistId': 'RDmix', 'title': 'Mix'}]}]
        y.get_watch_playlist.return_value = {'tracks': [{'videoId': 'mix-' + str(i)} for i in range(12)]}
        with patch.object(feeds.music, 'api', return_value=y):
            result = [self.job('youtube_home').step(self.con) for _ in range(4)]
        self.assertEqual([x['feed']['candidates'] for x in result], [1, 8, 1, 4])
        self.assertTrue(all(call.kwargs['limit'] == 20 for call in y.get_home.call_args_list))
        self.assertEqual(self.deliveries[-1][1][0]['videoId'], 'mix-8')

    def test_yt_radio_uses_known_twin_and_ignores_foreign_ids(self):
        self.like('sp:catalog', 'AbCdEf123_-')
        self.like('sc:without-twin')
        y = Mock()
        y.get_watch_playlist.return_value = {'tracks': [{'videoId': 'AbCdEf123_-'}, {'videoId': 'radio-track'}]}
        with patch.object(feeds.music, 'api', return_value=y):
            result = self.job('youtube_radio').step(self.con)
        y.get_watch_playlist.assert_called_once_with(videoId='AbCdEf123_-', radio=True, limit=9)
        self.assertEqual(result['feed']['candidates'], 1)
        self.assertEqual(result['feed']['key'], 'AbCdEf123_-')

    def test_403_is_explicit_persistent_cooldown_without_retry(self):
        error = HTTPError('https://example.test/private', 403, 'Denied', {}, None)
        with patch.object(feeds.spotify, 'get', side_effect=error) as get:
            a = self.job('spotify_saved').step(self.con)
            b = self.job('spotify_saved').step(self.con)
        self.assertEqual(get.call_count, 1)
        self.assertIn('403', a['skipped'])
        self.assertIn('403', b['skipped'])
        self.assertEqual(self.deliveries, [])

    def test_missing_seed_skips_without_provider_request(self):
        with patch.object(feeds.sc, 'related') as sc, patch.object(feeds.music, 'api') as yt:
            self.assertIn('skipped', self.job('soundcloud_related').step(self.con))
            self.assertIn('skipped', self.job('youtube_radio').step(self.con))
        sc.assert_not_called()
        yt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
