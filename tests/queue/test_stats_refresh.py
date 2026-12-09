import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import player


class StatsRefreshTests(unittest.TestCase):
    def test_simultaneous_cold_requests_share_one_pool_scan(self):
        start = threading.Barrier(8)
        entered, release = threading.Event(), threading.Event()
        snapshot = {"counts": {"pool": 24}}

        def collect():
            entered.set()
            self.assertTrue(release.wait(5))
            return snapshot

        def request():
            start.wait(5)
            return player.stats()

        with patch.object(player, "_stats_snapshot", None), patch.object(
            player, "_collect_stats", side_effect=collect
        ) as scan, ThreadPoolExecutor(max_workers=8) as workers:
            requests = [workers.submit(request) for _ in range(8)]
            self.assertTrue(entered.wait(5))
            release.set()
            self.assertEqual([request.result(5) for request in requests], [snapshot] * 8)
            scan.assert_called_once_with()

    def test_expired_snapshot_served_while_one_request_refreshes(self):
        entered, release = threading.Event(), threading.Event()
        old, new = {"ready": 1}, {"ready": 2}

        def collect():
            entered.set()
            self.assertTrue(release.wait(5))
            return new

        with patch.object(player, "_stats_snapshot", (player.music.DB, 0, old)), patch.object(
            player, "_collect_stats", side_effect=collect
        ) as scan, ThreadPoolExecutor(max_workers=2) as workers:
            refresh = workers.submit(player.stats)
            self.assertTrue(entered.wait(5))
            try:
                self.assertEqual(workers.submit(player.stats).result(2), old)
            finally:
                release.set()
            self.assertEqual(refresh.result(5), new)
            self.assertEqual(player.stats(), new)
            scan.assert_called_once_with()

    def test_failed_scan_can_be_retried(self):
        scan = Mock(side_effect=[RuntimeError("database busy"), {"ready": 3}])
        with patch.object(player, "_stats_snapshot", None), patch.object(player, "_collect_stats", scan):
            with self.assertRaises(RuntimeError):
                player.stats()
            self.assertEqual(player.stats(), {"ready": 3})
