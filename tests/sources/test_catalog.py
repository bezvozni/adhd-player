import json
import sqlite3
import time
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, patch

import catalog
import catalog_sync
import source_graph
from sources import platform_search


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.execute("pragma foreign_keys=on")
        catalog.ensure(self.con)

    def test_playlist_versions_keep_exact_order_and_repeated_tracks(self):
        a = {"id": "a", "name": "First"}
        b = {"id": "b", "name": "Second"}
        initial = [{"item": a, "added_at": "2026-11-24"}, {"item": b}, {"item": a}]
        for rows in (initial, initial, [{"item": b}, {"item": a}]):
            catalog.capture_collection(self.con, "spotify", "playlist", "list-a", "Test", "api:playlist", rows)
        select = """select r.position,e.external_id from {view} o join catalog_relation r on r.observation_id=o.id
                    join catalog_entity e on e.id=r.target_id where o.source='api:playlist' order by o.id,r.position"""
        self.assertEqual(self.con.execute(select.format(view="catalog_observation")).fetchall(),
                         [(0, "a"), (1, "b"), (2, "a"), (0, "b"), (1, "a")])
        self.assertEqual(self.con.execute(select.format(view="catalog_latest")).fetchall(), [(0, "b"), (1, "a")])

    def test_tracks_share_isrc_but_keep_provider_identities(self):
        track = {"id": "123", "name": "Song", "external_ids": {"isrc": "DEABC2600123"},
                 "artists": [{"id": "artist", "name": "Artist"}], "album": {"id": "album", "name": "Album"}}
        catalog.capture_track(self.con, "spotify", track, "catalog")
        catalog.capture_track(self.con, "soundcloud", {"id": 123, "title": "Song",
                              "publisher_metadata": {"isrc": "DE-ABC-26-00123"},
                              "user": {"id": 123, "username": "Uploader"}}, "catalog")
        self.assertEqual(self.con.execute("select count(*) from catalog_entity where kind='track'").fetchone(), (2,))
        self.assertEqual(self.con.execute("select count(distinct target_id),count(*) from catalog_relation "
                                         "where relation='has_isrc'").fetchone(), (1, 2))
        self.assertEqual(self.con.execute("pragma foreign_key_check").fetchall(), [])

    def test_account_evidence_uses_new_members_and_respects_empty_refresh(self):
        graph = source_graph
        self.con.execute('create table tracks(videoId text primary key, artists text)')
        self.con.execute("insert into tracks values ('sp:old','Old'),('sp:keep','Keep')")
        saved = graph.register(self.con, 'spotify', 'saved', 'account:saved')
        legacy_playlist = graph.register(self.con, 'spotify', 'playlists', 'account:old-list')
        graph.link(self.con, 'sp:old', saved)
        graph.link(self.con, 'sp:keep', legacy_playlist)
        self.assertEqual(dict((v, s) for v, _, s in graph.account_evidence(self.con)), {'sp:old': .85, 'sp:keep': .4})

        new = {'id': 'new', 'name': 'New song', 'artists': [{'id': 'band', 'name': 'New band'}]}
        catalog.capture_collection(self.con, 'spotify', 'saved', 'me', 'Saved', 'api:saved', [new])
        catalog.capture_collection(self.con, 'spotify', 'history', 'me', 'History', 'api:history', [new, new])
        self.assertEqual(set(graph.account_evidence(self.con)), {('sp:keep', 'Keep', .4), ('sp:new', 'New band', .85)})
        catalog.capture_collection(self.con, 'spotify', 'saved', 'me', 'Saved', 'api:saved', [])
        self.assertEqual(set(graph.account_evidence(self.con)), {('sp:keep', 'Keep', .4), ('sp:new', 'New band', .2)})

    def test_artwork_uses_largest_trusted_image_from_the_native_track(self):
        catalog.capture_track(self.con, "spotify", {"id": "song", "artists": [{"id": "artist"}], "album": {"images": [
            {"url": "https://i.scdn.co/image/small", "width": 64},
            {"url": "https://i.scdn.co/image/large", "width": 640},
            {"url": "https://foreign.example/cover", "width": 1024},
        ]}}, "fixture")
        catalog.capture_library_entities(self.con, "spotify", "artist", [{"id": "artist", "images": [
            {"url": "https://i.scdn.co/image/artist", "width": 400},
        ]}], "fixture")
        catalog.capture_track(self.con, "soundcloud", {"id": "song", "artwork_url": "https://i.scdn.co/image/large"},
                              "fixture")
        self.assertEqual(catalog.artwork_urls(self.con, ["sp:song","sc:song","missing"]),
                         {"sp:song": ["https://i.scdn.co/image/large","https://i.scdn.co/image/artist"]})

    def test_feed_keeps_raw_music_and_discovery_even_without_admission(self):
        sid = source_graph.register(self.con, "tiktok", "foryou", "account")
        catalog.capture_page(self.con, "tiktok", [{"id": "123456", "source_video_id": "234567", "original": True,
                             "authorName": "Artist", "playUrl": "https://example.net/file?token=secret",
                             "token": "secret", "url": "https://www.youtube.com/watch?v=1234&token=secret"}], sid)
        row = self.con.execute("select metadata_json from catalog_observation where source='discovery:foryou'").fetchone()
        data = json.loads(row[0])
        self.assertEqual(data["authorName"], "Artist")
        self.assertEqual(data["url"], "https://www.youtube.com/watch?v=1234")
        self.assertNotIn("secret", row[0])
        self.assertEqual(set(self.con.execute("select relation from catalog_relation")), {("offered",), ("found_in_video",)})

    def test_future_retry_uses_receipt_without_fetching_again(self):
        blocked = Mock(side_effect=HTTPError("https://example.net", 429, "limit", {"Retry-After": "120"}, None))
        for _ in range(2):
            catalog_sync.refresh(self.con, "spotify", "history", blocked, len)
        self.assertEqual(blocked.call_count, 1)
        self.assertEqual(self.con.execute("select status,items from catalog_refresh").fetchone(), ("HTTP 429", 0))

    def test_pagination_keeps_filters_and_rejects_other_endpoints(self):
        fetch = Mock(side_effect=[{"items": [1], "next": "https://api.spotify.com/v1/me/following?after=2&token=secret"},
                                  {"items": [2]}])
        args = ("me/following", "api.spotify.com", "/v1/")
        self.assertEqual(catalog_sync.pages(fetch, *args, base={"type": "artist"}), [1, 2])
        self.assertEqual(fetch.call_args.kwargs, {"after": "2", "type": "artist"})
        fetch = Mock(return_value={"items": [], "next": "https://example.net/v1/me/following?after=2"})
        with self.assertRaisesRegex(ValueError, "unexpected pagination target"):
            catalog_sync.pages(fetch, *args)

    def test_spotify_search_rate_limit_yields_the_next_source_turn(self):
        error = HTTPError("https://api.spotify.com/v1/search", 429, "limit", {"Retry-After": "120"}, None)
        with patch("spotify.connected", return_value=True), patch("spotify.get", side_effect=error), \
                patch("sources.platform_search.time.time", return_value=1000):
            result = platform_search.spotify_step(self.con)
        self.assertIn("429", result["skipped"])
        until, = self.con.execute("select v from feed_state where k='spotify_search:cooldown'").fetchone()
        self.assertEqual(float(until), 1120)

    def test_spotify_search_year_range_ends_at_the_current_year(self):
        new_year_2027 = time.gmtime(1798761600)  # 2027-01-01 00:00 UTC
        search = Mock(return_value={"tracks": {"items": []}})
        with patch("spotify.connected", return_value=True), patch("spotify.get", search), \
                patch("sources.platform_search.foreign.to_pool", return_value={"candidates": 0, "passed": 0}), \
                patch("sources.platform_search.time.gmtime", return_value=new_year_2027):
            platform_search.spotify_step(self.con)
        self.assertTrue(search.call_args.kwargs["q"].endswith(" year:2022-2027"), search.call_args.kwargs["q"])


if __name__ == "__main__":
    unittest.main()
