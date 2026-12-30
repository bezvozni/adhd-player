# -*- coding: utf-8 -*-
import sqlite3
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

import player
import server
import volume_events


def _spy():
    """Return (real_connection, mock_connection): the mock forwards writes to the real one but close() is a no-op."""
    real = sqlite3.connect(":memory:")
    spy = Mock()
    spy.execute = Mock(side_effect=real.execute)
    spy.commit = Mock(side_effect=real.commit)
    spy.close = Mock()
    return real, spy


class VolumeWaitTests(unittest.TestCase):
    def test_returns_as_soon_as_windows_moves(self):
        readings = iter([-10.0, -10.0, -10.0, -14.5])
        with patch.object(volume_events.desktop, "system_volume_db", side_effect=lambda: next(readings)), \
             patch.object(volume_events.desktop, "system_volume", return_value=40):
            self.assertEqual(volume_events.wait_volume_change(-10.0, timeout=5, every=0), {"volume": 40, "db": -14.5})

    def test_windows_change_event_wakes_the_wait(self):
        readings = iter([-10.0, -6.0])
        waits = []
        with patch.object(volume_events.desktop, "system_volume_db", side_effect=lambda: next(readings)), \
             patch.object(volume_events.desktop, "system_volume", return_value=60), \
             patch.object(volume_events.desktop, "wait_volume_event", side_effect=waits.append):
            self.assertEqual(volume_events.wait_volume_change(-10.0), {"volume": 60, "db": -6.0})
        self.assertEqual(len(waits), 1)

    def test_unknown_volume_or_first_look_returns_at_once(self):
        with patch.object(volume_events.desktop, "system_volume_db", return_value=None), \
             patch.object(volume_events.desktop, "system_volume", return_value=None):
            self.assertEqual(volume_events.wait_volume_change(-10.0), {"volume": None, "db": None})
        with patch.object(volume_events.desktop, "system_volume_db", return_value=-3.0), \
             patch.object(volume_events.desktop, "system_volume", return_value=80):
            self.assertEqual(volume_events.wait_volume_change(None), {"volume": 80, "db": -3.0})

    def test_gives_up_after_the_timeout(self):
        with patch.object(volume_events.desktop, "system_volume_db", return_value=-10.0), \
             patch.object(volume_events.desktop, "system_volume", return_value=50):
            self.assertEqual(volume_events.wait_volume_change(-10.0, timeout=0.05, every=0.01)["db"], -10.0)


class VolumeChangeTests(unittest.TestCase):
    def record(self, *calls, table=None):
        """Run each (function, args) against an in-memory database; returns it."""
        real, spy = _spy()
        if table:
            real.execute(table)
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            for function, args in calls:
                function(*args)
        return real

    def test_an_older_pages_like_has_no_delta_and_says_it_came_from_the_page(self):
        real = self.record((volume_events.record_volume_change, ("sp:fixture", 40)),
                           (volume_events.record_volume_change, ("sp:fixture", 45)))
        rows = real.execute("select videoId, level, delta, direction, source from volume_changes").fetchall()
        # The delta between two unrelated rows meant nothing (a tap may not move Windows): NULL since #285.
        self.assertEqual(rows, [("sp:fixture", 40, None, None, "page"), ("sp:fixture", 45, None, None, "page")])
        self.assertFalse(hasattr(volume_events, "_last_volume"), "no process-wide memory of the last level")
        real.close()

    def test_volume_key_records_up_without_a_windows_change(self):
        real = self.record((volume_events.record_volume_change, ("sp:fixture", 40, "up")),
                           (volume_events.record_volume_change, ("sp:fixture", 40, "sideways")))
        rows = real.execute("select level, delta, direction from volume_changes").fetchall()
        self.assertEqual(rows, [(40, None, "up"), (40, None, None)])
        real.close()

    def test_volume_change_keeps_the_second_in_the_track_and_the_occurrence(self):
        real = self.record((volume_events.record_volume_change, ("sp:fixture", 40, "up", 73.2468, 12)),
                           (volume_events.record_volume_change, ("sp:fixture", 41, "up", "bad", None)))
        rows = real.execute("select pos_s, queue_id from volume_changes order by rowid").fetchall()
        self.assertEqual(rows, [(73.247, 12), (None, None)])
        real.close()

    def test_old_volume_table_gains_the_new_columns(self):
        real = self.record((volume_events.record_volume_change, ("sp:fixture", 40, "up", 5, -3)),
                           table="create table volume_changes(videoId text, at text, level int, delta int, "
                                 "direction text)")
        self.assertEqual(real.execute("select count(*), max(queue_id), max(source) from volume_changes").fetchone(),
                         (1, -3, "page"))
        columns = {row[1] for row in real.execute("pragma table_info(volume_changes)")}
        self.assertTrue({"pos_s", "queue_id", "source", "net_db", "windows_db", "gain_db", "heard_db"} <= columns)
        real.close()

    def test_record_like_writes_the_new_columns(self):
        row = {"videoId": "sp:fixture", "level": 47.6, "direction": "up", "pos": 12.34567, "queue_id": 9,
               "source": "key", "net_db": 2.123456, "windows_db": -10.3314, "gain_db": -1.0, "heard_db": -11.3314}
        real = self.record((volume_events.record_like, (row,)),
                           (volume_events.record_like, (dict(row, level=None, pos=-1, queue_id="x", net_db=float("nan"),
                                                             source="hand"),)))
        rows = real.execute("select videoId, level, delta, direction, pos_s, queue_id, source, net_db, windows_db, "
                            "gain_db, heard_db from volume_changes order by rowid").fetchall()
        self.assertEqual(rows, [("sp:fixture", 48, None, "up", 12.346, 9, "key", 2.123, -10.331, -1.0, -11.331),
                                ("sp:fixture", None, None, "up", None, None, "hand", None, -10.331, -1.0, -11.331)])
        real.close()

    def test_an_old_table_gets_the_new_columns(self):
        old = ("create table volume_changes(videoId text, at text, level int, delta int, direction text, pos_s real, "
               "queue_id integer)")
        row = {"videoId": "a", "level": 50, "direction": "up", "pos": 1, "queue_id": 2, "source": "hand",
               "net_db": 1.0, "windows_db": -10.0, "gain_db": -2.0, "heard_db": -12.0}
        real = self.record((volume_events.record_like, (row,)), table=old)
        self.assertEqual(real.execute("select source, heard_db from volume_changes").fetchone(), ("hand", -12.0))
        real.close()

    def test_the_old_routes_bodies_are_checked(self):
        self.assertEqual(volume_events.parse_set({"db": -12}), {"db": -12.0})
        self.assertEqual(volume_events.parse_set({"level": 40, "videoId": "a"}),
                         {"level": 40.0, "videoId": "a", "silent": False})
        self.assertEqual(volume_events.parse_set({"level": None}), {})
        self.assertEqual(volume_events.parse_set({}), {})
        for body in ({"db": True}, {"db": "x"}, {"db": float("nan")}, {"level": float("inf")}, {"level": "5"}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                volume_events.parse_set(body)
        event = {"videoId": "a", "level": 30, "direction": "up", "pos": 2.5, "queue_id": 4}
        self.assertEqual(volume_events.parse_event(event), {**event, "level": 30.0})
        self.assertIsNone(volume_events.parse_event(dict(event, level=None)))
        for change in ({"level": True}, {"level": "30"}, {"pos": float("nan")}, {"pos": "x"}, {"queue_id": True},
                       {"queue_id": [1]}, {"videoId": 3}, {"direction": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                volume_events.parse_event(dict(event, **change))

    def test_played_segments_are_kept_as_json(self):
        self.assertEqual(player.played_segments([[0, 12.34567], [40, 55.5], ["x", 1], [9, 3]]),
                         '[[0.0, 12.346], [40.0, 55.5]]')
        self.assertEqual(player.played_segments([]), '[]')
        self.assertIsNone(player.played_segments(None))

    def test_record_volume_change_ignores_non_numeric_level(self):
        real, spy = _spy()
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            volume_events.record_volume_change("sp:fixture", None)
        spy.execute.assert_not_called()
        real.close()


class StartupTiming(unittest.TestCase):
    def test_first_sound_is_logged_once_per_page(self):
        import io, json as _json
        from unittest.mock import MagicMock
        handler = MagicMock()
        handler.path = "/api/startup"
        body = _json.dumps({"ms": 4321, "videoId": "sp:fixture"}).encode()
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        with patch.object(volume_events.music, "log") as log:
            server.Handler.do_POST(handler)
        self.assertIn("first sound 4321 ms", log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
