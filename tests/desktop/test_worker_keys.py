"""The worker keeps the keys running without listing every process on the PC once a second (issue #190)."""
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

import desktop
import music
import updates
import worker


class Finished(Exception):
    pass


class WorkerKeysWatchTests(unittest.TestCase):
    def keys_checks(self, page_open, seconds, code_time=lambda now: 1.0):
        """Run worker.run() on a fake clock for `seconds`; page_open(now) says whether a player page is open and
        code_time(now) when the keys' code last changed. Returns the times at which the worker checked the keys."""
        clock = [0.0]
        checks = []

        def sleep(s):
            clock[0] += s
            if clock[0] >= seconds:
                raise Finished

        with patch.object(worker, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0])), \
                patch.object(worker, "_prepare_process"), patch.object(worker, "_prepare_database"), \
                patch.object(worker, "_start_background_jobs"), patch.object(worker, "_upkeep_pass"), \
                patch.object(worker, "_thread"), patch.object(updates, "watch"), patch.object(updates, "serving"), \
                patch.object(desktop, "single_instance", return_value=Mock()), \
                patch.object(desktop, "keys_code_time", side_effect=lambda: code_time(clock[0])), \
                patch.object(desktop, "ensure_hotkeys", side_effect=lambda log: checks.append(clock[0])), \
                patch.object(music, "preparation_allowed", side_effect=lambda: not page_open(clock[0])), \
                patch.object(music, "log"), patch.dict(sys.modules, {"diversity": SimpleNamespace(_encode=Mock())}):
            with self.assertRaises(Finished):
                worker.run()
        return checks

    def test_keys_are_checked_while_a_page_keeps_the_style_model_waiting(self):
        # The exe's window is open from the worker's start, so the style-model warm-up waits all that time.
        self.assertEqual(self.keys_checks(page_open=lambda now: True, seconds=60), [0, 30])

    def test_an_open_page_gets_about_two_keys_checks_a_minute(self):
        # No page at first, so the warm-up is over; from second 10 the listener plays music for a minute.
        checks = self.keys_checks(page_open=lambda now: now >= 10, seconds=70)
        self.assertEqual([t for t in checks if t >= 10], [30, 60])

    def test_changed_keys_code_is_checked_at_once(self):
        # An update writes a new keys.py at second 7: the old copy must not keep running for half a minute.
        checks = self.keys_checks(page_open=lambda now: True, seconds=60,
                                  code_time=lambda now: 2.0 if now >= 7 else 1.0)
        self.assertEqual(checks, [0, 7, 37])


if __name__ == "__main__":
    unittest.main()
