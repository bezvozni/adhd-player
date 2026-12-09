"""Bulk preparation yields between operations and does not claim partial success."""
import sqlite3
import unittest
from unittest.mock import MagicMock, Mock, patch

import catalog
import catalog_sync
import intro
import music
import worker


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.addCleanup(self.con.close)
        catalog.ensure(self.con)

    def test_open_player_does_not_start_resource_fetch_or_write_success(self):
        fetch, store = Mock(), Mock()
        with patch.object(music, 'preparation_allowed', return_value=False):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.refresh(self.con, 'youtube', 'liked', fetch, store)
        fetch.assert_not_called()
        store.assert_not_called()
        self.assertEqual(self.con.execute('select count(*) from catalog_refresh').fetchone()[0], 0)

    def test_opening_during_pagination_stops_before_next_request(self):
        fetch = Mock(return_value={'items': [1], 'next': 'https://api.spotify.com/v1/me/tracks?offset=1'})
        with patch.object(music, 'preparation_allowed', side_effect=[True, False]):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.pages(fetch, 'me/tracks', 'api.spotify.com', '/v1/')
        self.assertEqual(fetch.call_count, 1)

    def test_yielded_resource_is_not_marked_failed_or_complete(self):
        fetch = Mock(side_effect=catalog_sync.PreparationPaused())
        with patch.object(music, 'preparation_allowed', return_value=True):
            with self.assertRaises(catalog_sync.PreparationPaused):
                catalog_sync.refresh(self.con, 'spotify', 'saved', fetch, len)
        self.assertEqual(self.con.execute('select count(*) from catalog_refresh').fetchone()[0], 0)

    def test_background_reassessment_does_not_start_next_candidate_in_battle(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = [('id', 'Song', 'Artist', 'TYPE', 'source')]
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'verdict') as judge:
            self.assertEqual(worker.reassess_pool(con), 0)
        judge.assert_not_called()

    def test_background_release_requests_yield_to_page_presence(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = [('id',)]
        con.execute.return_value.__iter__.return_value = [('id',)]
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'anon') as api:
            self.assertEqual(worker.fill_vtypes(con), 0)
        api.assert_not_called()

    def test_background_taste_embedding_does_not_start_in_battle(self):
        con = MagicMock()
        con.execute.return_value.fetchall.return_value = []
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(music, 'taste_sets', return_value=(['id'], [])), patch.object(music, 'emb_table'), patch.object(music, 'AUDIO', True), patch.object(music, 'embedding') as embed:
            self.assertEqual(music.taste_refresh(con)['fingerprinted_now'], 0)
        embed.assert_not_called()

    def test_bulk_sound_index_does_not_start_a_file_while_player_open(self):
        with patch.object(music, 'preparation_allowed', return_value=False), patch.object(intro, 'analyze') as analyze:
            self.assertEqual(intro.seed(self.con, [('known', None)], None), 0)
        analyze.assert_not_called()


if __name__ == '__main__':
    unittest.main()
