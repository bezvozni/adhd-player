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
    def tearDown(self):
        volume_events._last_volume[0] = None

    def test_record_volume_change_writes_level_delta_and_direction(self):
        real, spy = _spy()
        volume_events._last_volume[0] = 40
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            volume_events.record_volume_change("sp:fixture", 45)
        row = real.execute("select videoId, level, delta, direction from volume_changes").fetchone()
        self.assertEqual(row, ("sp:fixture", 45, 5, "up"))
        real.close()

    def test_volume_key_records_up_without_a_windows_change(self):
        real, spy = _spy()
        volume_events._last_volume[0] = 40
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            volume_events.record_volume_change("sp:fixture", 40, "up")
        row = real.execute("select level, delta, direction from volume_changes").fetchone()
        self.assertEqual(row, (40, 0, "up"))
        real.close()

    def test_volume_change_keeps_the_second_in_the_track_and_the_occurrence(self):
        real, spy = _spy()
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            volume_events.record_volume_change("sp:fixture", 40, "up", 73.2468, 12)
            volume_events.record_volume_change("sp:fixture", 41, "up", "bad", None)
        rows = real.execute("select pos_s, queue_id from volume_changes order by rowid").fetchall()
        self.assertEqual(rows, [(73.247, 12), (None, None)])
        real.close()

    def test_old_volume_table_gains_the_new_columns(self):
        real, spy = _spy()
        real.execute("create table volume_changes(videoId text, at text, level int, delta int, direction text)")
        real.execute("insert into volume_changes values('old',datetime('now'),30,null,null)")
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", nullcontext()):
            volume_events.record_volume_change("sp:fixture", 40, "up", 5, -3)
        self.assertEqual(real.execute("select count(*), max(queue_id) from volume_changes").fetchone(), (2, -3))
        real.close()

    def test_the_page_gets_its_answer_while_the_database_is_busy(self):
        # #91: each held answer kept one of the browser's six connections to the worker.
        import threading
        import time as clock
        real = sqlite3.connect(":memory:", check_same_thread=False)
        spy = Mock()
        spy.execute = Mock(side_effect=real.execute)
        spy.commit = Mock(side_effect=real.commit)
        spy.close = Mock()
        busy = threading.Lock()
        busy.acquire()
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", busy):
            for level in (40, 46, 51, 56):
                answer = threading.Thread(target=server.post_volume_event, daemon=True,
                                          args=(None, {"videoId": "sp:fixture", "level": level, "direction": "up"}))
                answer.start()
                answer.join(0.5)
                if answer.is_alive():
                    busy.release()
                    self.fail("the answer waited for music._lock")
            self.assertFalse(any("insert" in str(c) for c in spy.execute.call_args_list), "nothing written while the lock is held")
            busy.release()
            deadline = clock.monotonic() + 5
            while clock.monotonic() < deadline:
                try:
                    if real.execute("select count(*) from volume_changes").fetchone()[0] == 4:
                        break
                except sqlite3.OperationalError:
                    pass
                clock.sleep(0.02)
            rows = real.execute("select level, delta, direction from volume_changes order by rowid").fetchall()
        self.assertEqual(rows, [(40, None, "up"), (46, 6, "up"), (51, 5, "up"), (56, 5, "up")])
        real.close()

    def test_rows_join_the_queue_in_the_order_of_their_deltas(self):
        # Two windows can post the same hand move at once: the row whose delta refers to the other must not be stored
        # before it.
        import queue
        import threading
        import time as clock
        real_queue, first = queue.SimpleQueue(), threading.Event()

        class SlowQueue:
            def put(self, row):
                if not first.is_set():
                    first.set()
                    clock.sleep(0.2)     # the first request is slow between its delta and its place in the queue
                real_queue.put(row)

        alive = Mock()
        alive.is_alive.return_value = True
        with patch.object(volume_events, "_rows", SlowQueue()), patch.object(volume_events, "_writer", {"thread": alive}):
            a = threading.Thread(target=volume_events.queue_volume_change, args=("sp:fixture", 40, "up"))
            a.start()
            first.wait(2)
            b = threading.Thread(target=volume_events.queue_volume_change, args=("sp:fixture", 46, "up"))
            b.start()
            a.join(2)
            b.join(2)
        rows = [real_queue.get_nowait()[1:3] for _ in range(real_queue.qsize())]
        self.assertEqual(rows, [(40, None), (46, 6)])

    def test_a_writer_that_died_is_replaced(self):
        import threading
        import time as clock
        real = sqlite3.connect(":memory:", check_same_thread=False)
        spy = Mock()
        spy.execute = Mock(side_effect=real.execute)
        spy.commit = Mock(side_effect=real.commit)
        spy.close = Mock()
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        with patch.object(volume_events.music, "db", return_value=spy), \
             patch.object(volume_events.music, "_lock", threading.Lock()), \
             patch.object(volume_events, "_writer", {"thread": dead}):
            volume_events.queue_volume_change("sp:fixture", 40, "up")
            deadline = clock.monotonic() + 5
            stored = 0
            while clock.monotonic() < deadline and not stored:
                try:
                    stored = real.execute("select count(*) from volume_changes").fetchone()[0]
                except sqlite3.OperationalError:
                    pass
                clock.sleep(0.02)
        self.assertEqual(stored, 1)
        real.close()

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
